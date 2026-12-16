"""带成交量的数据加载器（在load_matrix基础上增加volume矩阵）。"""
import json
import numpy as np
from pathlib import Path


def load_matrix_with_vol():
    """返回 dates, close[D,N], high, low, volume[D,N], etf[N], syms[N]"""
    raw = []
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        try:
            bars = json.load(open(fp, encoding='utf-8'))['bars']
            if len(bars) < 200:
                continue
            sym = fp.stem
            raw.append({
                'sym': sym,
                'dates': [b[0] for b in bars],
                'cl': np.array([b[2] for b in bars], np.float32),
                'hi': np.array([b[3] for b in bars], np.float32),
                'lo': np.array([b[4] for b in bars], np.float32),
                'vol': np.array([b[5] for b in bars], np.float32),
                'etf': sym[0] in ('5', '1'),
            })
        except Exception:
            continue
    dates = sorted(set(d for s in raw for d in s['dates']))
    D, N = len(dates), len(raw)
    print(f'{N}只 × {D}日（含成交量）')
    close = np.full((D, N), np.nan, np.float32)
    high = np.full((D, N), np.nan, np.float32)
    low = np.full((D, N), np.nan, np.float32)
    vol = np.full((D, N), np.nan, np.float32)
    for si, s in enumerate(raw):
        dm = {d: i for i, d in enumerate(s['dates'])}
        for gi, d in enumerate(dates):
            li = dm.get(d)
            if li is not None:
                close[gi, si] = s['cl'][li]
                high[gi, si] = s['hi'][li]
                low[gi, si] = s['lo'][li]
                vol[gi, si] = s['vol'][li]
    etf = np.array([s['etf'] for s in raw])
    syms = [s['sym'] for s in raw]
    return dates, close, high, low, vol, etf, syms
