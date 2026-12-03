#!/usr/bin/env python3
"""
Ryu SDN Controller (OpenFlow 1.3) for Multi-Zone Campus Network:
- Models the 6-switch, 8-host campus topology (s1..s6, h1..h4, edge1..edge2, origin1, cloud1)
- Polls OpenFlow port stats every 1.5s and logs to telemetry/port_stats.csv
- Computes congestion-aware path costs from live link utilization + base delay
- Reroutes traffic dynamically when link utilization exceeds threshold (with cooldown)
- Logs path switches to telemetry/reroute_events.csv
"""

import csv
import heapq
import os
import time

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, DEAD_DISPATCHER, set_ev_cls
from ryu.lib import hub
from ryu.lib.packet import ethernet, ether_types, packet
from ryu.ofproto import ofproto_v1_3


POLL_INTERVAL = 1.5          # seconds between port stats polls
CONGESTION_THRESHOLD = 0.70  # 70% link utilization triggers congestion handling
REROUTE_COOLDOWN = 6.0       # minimum seconds between dynamic reroutes


# Host MAC -> (attach_dpid, attach_port_no, zone_label)
HOST_INFO = {
    "00:00:00:00:01:01": (1, 1, "zone1_lab"),     # h1 on s1 port 1
    "00:00:00:00:01:02": (1, 2, "zone1_lab"),     # h2 on s1 port 2
    "00:00:00:00:01:10": (1, 3, "zone1_edge"),    # edge1 on s1 port 3
    "00:00:00:00:02:01": (2, 1, "zone2_exam"),    # h3 on s2 port 1
    "00:00:00:00:02:02": (2, 2, "zone2_exam"),    # h4 on s2 port 2
    "00:00:00:00:02:10": (2, 3, "zone2_edge"),    # edge2 on s2 port 3
    "00:00:00:00:10:10": (5, 4, "core_origin"),   # origin1 on s5 port 4
    "00:00:00:00:10:20": (6, 4, "core_cloud"),    # cloud1 on s6 port 4
}

# Directed switch-to-switch links matching CampusMultiZoneTopo in topo.py:
# (src_dpid, src_port) -> (dst_dpid, dst_port, bw_mbps, base_delay_ms)
SWITCH_LINKS = {
    # s1 (dpid=1) <-> s3 (port 4), s4 (port 5)
    (1, 4): (3, 1, 60.0, 4.0),
    (1, 5): (4, 1, 15.0, 6.0),

    # s2 (dpid=2) <-> s3 (port 4), s4 (port 5)
    (2, 4): (3, 2, 60.0, 4.0),
    (2, 5): (4, 2, 15.0, 6.0),

    # s3 (dpid=3) <-> s1 (port 1), s2 (port 2), s4 (port 3), s5 (port 4), s6 (port 5)
    (3, 1): (1, 4, 60.0, 4.0),
    (3, 2): (2, 4, 60.0, 4.0),
    (3, 3): (4, 3, 40.0, 3.0),
    (3, 4): (5, 1, 100.0, 3.0),
    (3, 5): (6, 1, 100.0, 4.0),

    # s4 (dpid=4) <-> s1 (port 1), s2 (port 2), s3 (port 3), s5 (port 4), s6 (port 5)
    (4, 1): (1, 5, 15.0, 6.0),
    (4, 2): (2, 5, 15.0, 6.0),
    (4, 3): (3, 3, 40.0, 3.0),
    (4, 4): (5, 2, 40.0, 5.0),
    (4, 5): (6, 2, 60.0, 5.0),

    # s5 (dpid=5) <-> s3 (port 1), s4 (port 2), s6 (port 3)
    (5, 1): (3, 4, 100.0, 3.0),
    (5, 2): (4, 4, 40.0, 5.0),
    (5, 3): (6, 3, 100.0, 2.0),

    # s6 (dpid=6) <-> s3 (port 1), s4 (port 2), s5 (port 3)
    (6, 1): (3, 5, 100.0, 4.0),
    (6, 2): (4, 5, 60.0, 5.0),
    (6, 3): (5, 3, 100.0, 2.0),
}

# Host link bandwidths (Mbps) for telemetry utilization calculation
HOST_PORT_BW_MBPS = {
    (1, 1): 100.0,  # s1-h1
    (1, 2): 100.0,  # s1-h2
    (1, 3): 200.0,  # s1-edge1
    (2, 1): 100.0,  # s2-h3
    (2, 2): 100.0,  # s2-h4
    (2, 3): 200.0,  # s2-edge2
    (5, 4): 200.0,  # s5-origin1
    (6, 4): 200.0,  # s6-cloud1
}


class MultiZoneCongestionController(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(MultiZoneCongestionController, self).__init__(*args, **kwargs)
        self.datapaths = {}
        self.prev_stats = {}     # (dpid, port_no) -> (tx_bytes, timestamp)
        self.latest_util = {}    # (dpid, port_no) -> utilization fraction (0.0 .. 1.0+)
        self.active_paths = {}   # (src_mac, dst_mac) -> tuple of dpids

        self.last_reroute_time = 0.0

        os.makedirs("telemetry", exist_ok=True)
        self.stats_csv = os.path.join("telemetry", "port_stats.csv")
        self.reroute_csv = os.path.join("telemetry", "reroute_events.csv")
        self._init_csv_files()

        self.monitor_thread = hub.spawn(self._monitor_loop)

    def _init_csv_files(self):
        with open(self.stats_csv, mode="w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "timestamp",
                "dpid",
                "port_no",
                "tx_bytes",
                "rx_bytes",
                "tx_packets",
                "rx_packets",
                "tx_dropped",
                "rx_dropped",
                "util_pct",
                "congested",
            ])

        with open(self.reroute_csv, mode="w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow([
                "timestamp",
                "src_mac",
                "dst_mac",
                "old_path",
                "new_path",
                "trigger_dpid",
                "trigger_port",
                "trigger_util_pct",
            ])

    @set_ev_cls(ofp_event.EventOFPStateChange, [MAIN_DISPATCHER, DEAD_DISPATCHER])
    def _state_change_handler(self, ev):
        dp = ev.datapath
        if ev.state == MAIN_DISPATCHER:
            if dp.id not in self.datapaths:
                self.datapaths[dp.id] = dp
                self.logger.info("Registered switch s%s (dpid=%s)", dp.id, dp.id)
        elif ev.state == DEAD_DISPATCHER:
            if dp.id in self.datapaths:
                del self.datapaths[dp.id]
                self.logger.info("Disconnected switch s%s", dp.id)

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features_handler(self, ev):
        dp = ev.msg.datapath
        parser = dp.ofproto_parser
        ofproto = dp.ofproto

        match = parser.OFPMatch()
        actions = [
            parser.OFPActionOutput(ofproto.OFPP_CONTROLLER, ofproto.OFPCML_NO_BUFFER)
        ]
        self._add_flow(dp, priority=0, match=match, actions=actions)

    def _add_flow(self, dp, priority, match, actions, idle_timeout=0, hard_timeout=0):
        ofproto = dp.ofproto
        parser = dp.ofproto_parser
        inst = [parser.OFPInstructionActions(ofproto.OFPIT_APPLY_ACTIONS, actions)]
        mod = parser.OFPFlowMod(
            datapath=dp,
            priority=priority,
            idle_timeout=idle_timeout,
            hard_timeout=hard_timeout,
            match=match,
            instructions=inst,
        )
        dp.send_msg(mod)

    def _get_port_bw_mbps(self, dpid, port_no):
        if (dpid, port_no) in SWITCH_LINKS:
            return SWITCH_LINKS[(dpid, port_no)][2]
        return HOST_PORT_BW_MBPS.get((dpid, port_no), 100.0)

    def _link_cost(self, src_dpid, src_port):
        """
        Compute dynamic link cost combining base delay and congestion penalty.
        Higher utilization sharply increases cost so congested links are avoided.
        """
        _, _, bw_mbps, base_delay = SWITCH_LINKS[(src_dpid, src_port)]
        util = max(0.0, self.latest_util.get((src_dpid, src_port), 0.0))

        # Soft penalty for high load + strong penalty once near/above congestion threshold
        congestion_penalty = 25.0 * (util ** 2)
        if util >= CONGESTION_THRESHOLD:
            congestion_penalty += 100.0 * (util - CONGESTION_THRESHOLD + 0.1)

        # Slightly favor higher-bandwidth links when delays are similar
        bw_factor = 100.0 / max(bw_mbps, 1.0)
        return base_delay + bw_factor + congestion_penalty

    def _shortest_switch_path(self, start_dpid, end_dpid):
        """
        Dijkstra over switches using live congestion-aware link costs.
        Returns a list of tuples: [(dpid, out_port), ..., (end_dpid, None)]
        """
        if start_dpid == end_dpid:
            return [(start_dpid, None)]

        # Build adjacency: u -> list of (cost, v, out_port_on_u)
        adj = {d: [] for d in range(1, 7)}
        for (u, u_port), (v, _, _, _) in SWITCH_LINKS.items():
            adj.setdefault(u, []).append((self._link_cost(u, u_port), v, u_port))

        pq = [(0.0, start_dpid, [(start_dpid, None)])]
        best_cost = {start_dpid: 0.0}

        while pq:
            cost_so_far, curr, path = heapq.heappop(pq)
            if curr == end_dpid:
                return path
            if cost_so_far > best_cost.get(curr, float("inf")):
                continue

            for edge_cost, nxt, out_port in adj.get(curr, []):
                new_cost = cost_so_far + edge_cost
                if new_cost < best_cost.get(nxt, float("inf")):
                    best_cost[nxt] = new_cost
                    updated_path = path[:-1] + [(curr, out_port), (nxt, None)]
                    heapq.heappush(pq, (new_cost, nxt, updated_path))

        return None

    def _install_unicast_path(self, src_mac, dst_mac, priority=10, idle_timeout=30):
        """
        Compute and install OpenFlow rules along the selected path from src_mac to dst_mac.
        Returns the tuple of switch dpids used, or None if unavailable.
        """
        if src_mac not in HOST_INFO or dst_mac not in HOST_INFO:
            return None

        src_dpid, _, _ = HOST_INFO[src_mac]
        dst_dpid, dst_port, _ = HOST_INFO[dst_mac]

        switch_path = self._shortest_switch_path(src_dpid, dst_dpid)
        if not switch_path:
            return None

        dpid_tuple = tuple(d for d, _ in switch_path)

        for idx, (dpid, out_port) in enumerate(switch_path):
            dp = self.datapaths.get(dpid)
            if not dp:
                continue
            parser = dp.ofproto_parser

            if idx == len(switch_path) - 1:
                final_port = dst_port
            else:
                final_port = out_port

            match = parser.OFPMatch(eth_src=src_mac, eth_dst=dst_mac)
            actions = [parser.OFPActionOutput(final_port)]
            self._add_flow(
                dp,
                priority=priority,
                match=match,
                actions=actions,
                idle_timeout=idle_timeout,
            )

        self.active_paths[(src_mac, dst_mac)] = dpid_tuple
        return dpid_tuple

    def _monitor_loop(self):
        while True:
            for dp in list(self.datapaths.values()):
                self._request_stats(dp)
