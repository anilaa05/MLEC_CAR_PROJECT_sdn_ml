import csv
import json
import os
import numpy as np
import matplotlib.pyplot as plt
import requests

with open("config.json", "r", encoding="utf-8") as f:
    CONFIG = json.load(f)


def load_time_series(log_path, bucket_sec=2.0):
    timestamps = []
    file_counts = {}
    with open(log_path, "r", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            timestamps.append(float(row["timestamp"]))
            fid = row["file_id"]
            file_counts[fid] = file_counts.get(fid, 0) + 1

    if len(timestamps) < 10:
        raise ValueError("Not enough rows in cache_requests.csv yet. Run workload.py for ~90s first.")

    t0 = min(timestamps)
    t1 = max(timestamps)
    num_buckets = max(12, int((t1 - t0) / bucket_sec) + 1)
    series = np.zeros(num_buckets, dtype=np.float64)

    for ts in timestamps:
        idx = min(num_buckets - 1, int((ts - t0) / bucket_sec))
        series[idx] += 1.0

    top_file = max(file_counts.items(), key=lambda x: x[1])[0] if file_counts else CONFIG["files"][0]["id"]
    return series, top_file


def make_windows(scaled_series, lookback=5):
    X, y = [], []
    for i in range(len(scaled_series) - lookback):
        X.append(scaled_series[i : i + lookback])
        y.append(scaled_series[i + lookback])
    return np.array(X), np.array(y)


class SimpleLSTM:
    """Compact NumPy LSTM forecaster for 1D time-series windows."""

    def __init__(self, hidden_size=16, lr=0.008, seed=42):
        rng = np.random.default_rng(seed)
        self.h = hidden_size
        self.lr = lr
        scale = 0.25
        self.W = rng.normal(0, scale, size=(4 * hidden_size, 1 + hidden_size))
        self.b = np.zeros((4 * hidden_size, 1))
        self.b[hidden_size : 2 * hidden_size] = 0.5
        self.Wy = rng.normal(0, scale, size=(1, hidden_size))
        self.by = np.zeros((1, 1))

    @staticmethod
    def _sigmoid(z):
        z = np.clip(z, -15, 15)
        return 1.0 / (1.0 + np.exp(-z))

    def forward_seq(self, x_seq):
        h_prev = np.zeros((self.h, 1))
        c_prev = np.zeros((self.h, 1))
        cache = []

        for t in range(len(x_seq)):
            xt = np.array([[x_seq[t]]])
            concat = np.vstack([xt, h_prev])
            gates = self.W @ concat + self.b
            h = self.h

            i_gate = self._sigmoid(gates[0:h])
            f_gate = self._sigmoid(gates[h : 2 * h])
            g_gate = np.tanh(gates[2 * h : 3 * h])
            o_gate = self._sigmoid(gates[3 * h : 4 * h])

            c_curr = f_gate * c_prev + i_gate * g_gate
            h_curr = o_gate * np.tanh(c_curr)

            cache.append((concat, i_gate, f_gate, g_gate, o_gate, c_prev, c_curr, h_prev, h_curr))
            h_prev, c_prev = h_curr, c_curr

        y_hat = float((self.Wy @ h_prev + self.by)[0, 0])
        return y_hat, cache

    def train_step(self, x_seq, target):
        y_hat, cache = self.forward_seq(x_seq)
        err = y_hat - target

        dWy = err * cache[-1][8].T
        dby = np.array([[err]])
        dh_next = self.Wy.T * err
        dc_next = np.zeros((self.h, 1))

        dW = np.zeros_like(self.W)
        db = np.zeros_like(self.b)
        h = self.h

        for t in reversed(range(len(x_seq))):
            concat, ig, fg, gg, og, c_prev, c_curr, h_prev, h_curr = cache[t]
            tanh_c = np.tanh(c_curr)

            do = dh_next * tanh_c
            da_o = do * og * (1.0 - og)

            dc = dh_next * og * (1.0 - tanh_c ** 2) + dc_next
            df = dc * c_prev
            da_f = df * fg * (1.0 - fg)

            di = dc * gg
            da_i = di * ig * (1.0 - ig)

            dg = dc * ig
            da_g = dg * (1.0 - gg ** 2)

            d_gates = np.vstack([da_i, da_f, da_g, da_o])
            dW += d_gates @ concat.T
            db += d_gates

            d_concat = self.W.T @ d_gates
            h_prev_next = d_concat[1:, :]
            dc_next = dc * fg
            dh_next = h_prev_next

        for grad in (dW, db, dWy, dby):
            np.clip(grad, -5.0, 5.0, out=grad)

        self.W -= self.lr * dW
        self.b -= self.lr * db
        self.Wy -= self.lr * dWy
        self.by -= self.lr * dby

        return 0.5 * (err ** 2)

    def predict(self, x_seq):
        y_hat, _ = self.forward_seq(x_seq)
        return y_hat


def main():
    log_path = CONFIG["log_file"]
    series, top_file = load_time_series(log_path, bucket_sec=2.0)

    lookback = 5
    X_raw, y_raw = make_windows(series, lookback=lookback)
    n = len(X_raw)
    if n < 8:
        raise ValueError("Need more logged time buckets. Run workload.py for ~90s.")

    split = max(4, int(0.75 * n))
    X_train_raw, y_train_raw = X_raw[:split], y_raw[:split]
    X_test_raw, y_test_raw = X_raw[split:], y_raw[split:]

    mean_val = float(np.mean(y_train_raw))
    std_val = float(np.std(y_train_raw)) + 1e-6

    X_train = (X_train_raw - mean_val) / std_val
    y_train = (y_train_raw - mean_val) / std_val
    X_test = (X_test_raw - mean_val) / std_val

    model = SimpleLSTM(hidden_size=16, lr=0.008, seed=42)
    for _ in range(80):
        for i in range(len(X_train)):
            model.train_step(X_train[i], y_train[i])

    lstm_preds = []
    ma_preds = []
    for i in range(len(X_test)):
        pred_scaled = model.predict(X_test[i])
        pred_orig = max(0.0, pred_scaled * std_val + mean_val)
        lstm_preds.append(pred_orig)
        ma_preds.append(float(np.mean(X_test_raw[i][-3:])))

    lstm_preds = np.array(lstm_preds)
    ma_preds = np.array(ma_preds)

    lstm_mae = float(np.mean(np.abs(y_test_raw - lstm_preds)))
    lstm_rmse = float(np.sqrt(np.mean((y_test_raw - lstm_preds) ** 2)))
    ma_mae = float(np.mean(np.abs(y_test_raw - ma_preds)))
    ma_rmse = float(np.sqrt(np.mean((y_test_raw - ma_preds) ** 2)))

    print(f"[LSTM EVAL] Test windows={len(y_test_raw)} | Top demand file={top_file}")
    print(f"  Moving Avg Baseline -> MAE: {ma_mae:.2f}, RMSE: {ma_rmse:.2f}")
    print(f"  LSTM Forecaster     -> MAE: {lstm_mae:.2f}, RMSE: {lstm_rmse:.2f}")

    os.makedirs("plots", exist_ok=True)
    plt.figure(figsize=(8, 4.2))
    steps = np.arange(len(y_test_raw))
    plt.plot(steps, y_test_raw, marker="o", label="Actual Requests")
    plt.plot(steps, lstm_preds, marker="s", linestyle="--", label="LSTM Predicted")
    plt.plot(steps, ma_preds, marker="^", linestyle=":", label="Moving Avg Baseline")
    plt.title("Campus Traffic Demand: Actual vs. LSTM Forecast")
    plt.xlabel("Test Time Window (2s intervals)")
    plt.ylabel("Requests per Window")
    plt.legend()
    plt.tight_layout()
    out_plot = "plots/actual_vs_predicted.png"
    plt.savefig(out_plot, dpi=150)
    print(f"[SAVED] Plot written to {out_plot}")

    try:
        r = requests.post(
            f"http://{CONFIG['cache_host']}:{CONFIG['cache_port']}/prefetch",
            json={"file_id": top_file},
            timeout=5,
        )
        if r.status_code == 200:
            print(f"[PREFETCH] Pre-warmed '{top_file}' into Edge Cache")
    except Exception:
        pass


if __name__ == "__main__":
    main()