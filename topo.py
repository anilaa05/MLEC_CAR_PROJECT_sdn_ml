#!/usr/bin/env python3
"""
Multi-Zone Campus SDN Topology for Final-Year Prototype:
- Two campus access zones (Lab/Dept block on s1, Lecture/Exam block on s2)
- Two virtual edge cache servers (edge1, edge2)
- Redundant aggregation switches (s3, s4) and dual core switches (s5, s6)
- Origin server (origin1) and cloud fallback host (cloud1)
"""

from mininet.topo import Topo
from mininet.net import Mininet
from mininet.node import RemoteController, OVSSwitch
from mininet.link import TCLink
from mininet.cli import CLI
from mininet.log import setLogLevel, info


class CampusMultiZoneTopo(Topo):
    def build(self):
        # Switches (OpenFlow 1.3)
        # s1, s2: Access switches | s3, s4: Aggregation switches | s5, s6: Core switches
        s1 = self.addSwitch("s1", protocols="OpenFlow13")
        s2 = self.addSwitch("s2", protocols="OpenFlow13")
        s3 = self.addSwitch("s3", protocols="OpenFlow13")
        s4 = self.addSwitch("s4", protocols="OpenFlow13")
        s5 = self.addSwitch("s5", protocols="OpenFlow13")
        s6 = self.addSwitch("s6", protocols="OpenFlow13")

        # Hosts with fixed IPs and MACs
        h1 = self.addHost("h1", ip="10.0.1.1/24", mac="00:00:00:00:01:01")
        h2 = self.addHost("h2", ip="10.0.1.2/24", mac="00:00:00:00:01:02")
        edge1 = self.addHost("edge1", ip="10.0.1.10/24", mac="00:00:00:00:01:10")

        h3 = self.addHost("h3", ip="10.0.2.1/24", mac="00:00:00:00:02:01")
        h4 = self.addHost("h4", ip="10.0.2.2/24", mac="00:00:00:00:02:02")
        edge2 = self.addHost("edge2", ip="10.0.2.10/24", mac="00:00:00:00:02:10")

        origin1 = self.addHost("origin1", ip="10.0.10.10/24", mac="00:00:00:00:10:10")
        cloud1 = self.addHost("cloud1", ip="10.0.10.20/24", mac="00:00:00:00:10:20")

        # Zone 1 (Lab/Dept): s1
        self.addLink(h1, s1, bw=100, delay="2ms")
        self.addLink(h2, s1, bw=100, delay="2ms")
        self.addLink(edge1, s1, bw=200, delay="1ms")

        # Zone 2 (Lecture/Exam): s2
        self.addLink(h3, s2, bw=100, delay="2ms")
        self.addLink(h4, s2, bw=100, delay="2ms")
        self.addLink(edge2, s2, bw=200, delay="1ms")

        # Access -> Aggregation redundant uplinks
        # Path via s3 (higher capacity / primary path)
        self.addLink(s1, s3, bw=60, delay="4ms")
        self.addLink(s2, s3, bw=60, delay="4ms")

        # Path via s4 (tighter bottleneck link for congestion/rerouting experiments)
        self.addLink(s1, s4, bw=15, delay="6ms")
        self.addLink(s2, s4, bw=15, delay="6ms")

        # Inter-aggregation redundancy
        self.addLink(s3, s4, bw=40, delay="3ms")

        # Aggregation -> Core switches
        self.addLink(s3, s5, bw=100, delay="3ms")
        self.addLink(s4, s5, bw=40, delay="5ms")
        self.addLink(s3, s6, bw=100, delay="4ms")
        self.addLink(s4, s6, bw=60, delay="5ms")

        # Core inter-switch link
        self.addLink(s5, s6, bw=100, delay="2ms")

        # Core -> Origin & Cloud hosts
        self.addLink(s5, origin1, bw=200, delay="2ms")
        self.addLink(s6, cloud1, bw=200, delay="5ms")


def run():
    setLogLevel("info")
    topo = CampusMultiZoneTopo()
    net = Mininet(
        topo=topo,
        controller=lambda name: RemoteController(name, ip="127.0.0.1", port=6633),
        switch=OVSSwitch,
        link=TCLink,
        autoSetMacs=False,
        autoStaticArp=True,
    )
    info("*** Starting Multi-Zone Campus SDN Topology\n")
    net.start()
    CLI(net)
    info("*** Stopping Multi-Zone Campus SDN Topology\n")
    net.stop()


if __name__ == "__main__":
    run()
