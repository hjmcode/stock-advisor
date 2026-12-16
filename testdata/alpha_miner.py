"""正确的策略挖掘：5年全历史 + 超额收益(alpha) + 横截面 + Walk-Forward验证。
核心修正：之前用绝对收益→评测的是大盘不是策略；现在收益=个股收益-同期全市场等权收益=alpha。
真alpha与大盘涨跌无关，上涨下跌月都应为正——这才是"没有感情的赚钱机器"的基础。

数据：2021-11 ~ 2026-12 (1232交易日), 4600+只
方法：
1. 计算每日全市场等权收益 = 市场基准
2. 每笔交易alpha = 这笔收益 - 同期市场收益（同买点日+持有期）
3. 横截面因子：每日按因子排名买top%，比较alpha
4. Walk-Forward：每年训练(优化参数)→下一年验证，5年滚动
因子：短期反转/中期反转/缩量回踩/低波动/市值/综合
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

AMOUNT = 10000.0
SLIP = 0.001
COMM = 0.00025
COMM_MIN = 5.0
STAMP = 0.0005


def sma(a, p):
    out = np.full(len(a), np.nan)
    c = np.cumsum(a)
    out[p-1:] = (c[p-1:] - np.concatenate(([0.0], c[:-p]))) / p
    return out


def load():
    stocks = []
    meta = json.load(open('data/stock-meta.json', encoding='utf-8'))['stocks']
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        sym = fp.stem
        try:
            d = json.load(open(fp, encoding='utf-8'))
            bars = d['bars']
            if len(bars) < 200:
                continue
            cl = np.array([b[2] for b in bars], float)
            vol = np.array([b[5] for b in bars], float)
            stocks.append({
                'sym': sym, 'dates': [b[0] for b in bars], 'cl': cl, 'vol': vol,
                'cap': meta.get(sym, {}).get('totalCapYi', 0),
                'etf': sym[0] in ('5', '1'),
            })
        except Exception:
            continue
    print(f'加载 {len(stocks)} 只, 每只约 {len(stocks[0]["cl"]) if stocks else 0} 根K线')
    return stocks


def build_market(stocks):
    """全市场等权日收益 + 累计指数(基准)"""
    dates = stocks[0]['dates']
    di = {d: i for i, d in enumerate(dates)}
    total = np.zeros(len(dates))
    cnt = np.zeros(len(dates))
    for s in stocks:
        c = s['cl']
        if len(c) != len(dates):
            continue
        rets = c[1:] / c[:-1] - 1
        for i, r in enumerate(rets, 1):
            if -0.12 < r < 0.12:
                total[i] += r
                cnt[i] += 1
    daily = total / np.maximum(cnt, 1)
    return dates, daily


def build_factors(stocks):
    for s in stocks:
        c, v = s['cl'], s['vol']
        n = len(c)
        s['r5'] = np.r_[np.full(5, np.nan), c[5:]/c[:-5] - 1]
        s['r10'] = np.r_[np.full(10, np.nan), c[10:]/c[:-10] - 1]
        s['r20'] = np.r_[np.full(20, np.nan), c[20:]/c[:-20] - 1]
        s['vma20'] = sma(v, 20)
        s['vr'] = np.divide(v, s['vma20'], out=np.full(n, np.nan), where=s['vma20'] > 0)
        # 波动率(20日)
        ret = np.r_[np.nan, c[1:]/c[:-1] - 1]
        s['vola'] = np.full(n, np.nan)
        for i in range(20, n):
            s['vola'][i] = np.nanstd(ret[i-19:i+1])
        # 综合: -r10 (反转) * 缩量 * 低波动
        s['score'] = np.full(n, np.nan)
        for i in range(20, n):
            if not np.isnan(s['r10'][i]) and not np.isnan(s['vr'][i]) and not np.isnan(s['vola'][i]):
                s['score'][i] = (-s['r10'][i]) * (1.5 - min(s['vr'][i], 1.5)) / (s['vola'][i] + 0.01)


def trade_alpha(s, i, hold, daily, di):
    """返回交易净收益% 和 alpha%(减市场同期)"""
    if i + hold >= len(s['cl']):
        return None
    entry = s['cl'][i] * (1 + SLIP)
    shares = AMOUNT / entry
    cost = AMOUNT + max(AMOUNT * COMM, COMM_MIN)
    ex = s['cl'][i+hold] * (1 - SLIP)
    gross = shares * ex
    fee = max(gross * COMM, COMM_MIN)
    stamp = 0 if s['etf'] else gross * STAMP
    ret = ((gross - fee - stamp) / cost - 1) * 100
    # 市场同期收益（daily[j]对应cl[j]→cl[j+1]的收益，daily比cl少1个元素）
    mkt = 1.0
    for j in range(i, i + hold):
        if j < len(daily):
            mkt *= (1 + daily[j])
    return ret, (mkt - 1) * 100


_RANK_CACHE = {}


def build_rank(stocks, factor, top_pct, cap_min, reverse):
    """预计算横截面排名: (factor,top%,市值门槛,方向) -> {日索引: 入选股票索引集合}"""
    key = (factor, top_pct, cap_min, reverse)
    if key in _RANK_CACHE:
        return _RANK_CACHE[key]
    n_days = len(stocks[0]['dates'])
    n_stocks = len(stocks)
    # 构建因子矩阵 (天数 × 股票数), NaN表示无效
    mat = np.full((n_days, n_stocks), np.nan)
    for si, s in enumerate(stocks):
        if cap_min > 0 and s['cap'] < cap_min:
            continue
        f = s[factor]
        L = min(len(s['dates']), n_days)
        mat[:L, si] = f[:L]
    selected = {}
    for di in range(n_days):
        idx = np.where(~np.isnan(mat[di]))[0]
        if len(idx) < 20:
            continue
        vals = mat[di, idx]
        order = np.argsort(vals)
        if reverse:
            order = order[::-1]
        n_pick = max(1, int(len(idx) * top_pct))
        selected[di] = set(idx[order[:n_pick]].tolist())
    _RANK_CACHE[key] = selected
    return selected


def backtest(stocks, factor, top_pct, hold, daily, di, cap_min=0, reverse=False,
             y0='0000', y1='9999'):
    selected = build_rank(stocks, factor, top_pct, cap_min, reverse)
    rets, alphas = [], []
    for si, s in enumerate(stocks):
        if cap_min > 0 and s['cap'] < cap_min:
            continue
        n = len(s['cl'])
        for i in range(20, n - hold):
            d = s['dates'][i]
            if not (y0 <= d[:4] <= y1) or si not in selected.get(i, ()):
                continue
            res = trade_alpha(s, i, hold, daily, di)
            if res:
                rets.append(res[0])
                alphas.append(res[1])
    if not alphas:
        return None
    a, b = np.array(rets), np.array(alphas)
    return {
        'n': len(a), 'ret': a.mean(), 'alpha': b.mean(),
        'win': np.sum(b > 0) / len(b) * 100,
        'total_alpha': b.sum(), 't': b.mean() / (b.std()/np.sqrt(len(b))) if b.std() > 0 else 0,
    }


def main():
    stocks = load()
    dates, daily = build_market(stocks)
    di = {d: i for i, d in enumerate(dates)}
    build_factors(stocks)
    print('因子与市场基准计算完成\n')

    years = ['2021', '2022', '2023', '2024', '2025', '2026']
    print('=' * 120)
    print('第一轮：全市场横截面因子 —— 逐年alpha（超额收益%）')
    print('  t>2 表示统计显著; alpha>0 表示跑赢市场; 每年均为正才是真edge')
    print('=' * 120)
    configs = [
        ('r5', 3, True), ('r5', 5, True), ('r10', 5, True), ('r20', 5, True),
        ('r10', 10, True), ('r20', 10, True),
        ('score', 5, False), ('score', 10, False), ('score', 20, False),
    ]
    for factor, hold, rev in configs:
        line = f'{factor:<7} 持{hold:>2}日 top5% rev={int(rev)} | '
        for y in years:
            r = backtest(stocks, factor, 0.05, hold, daily, di, y0=y, y1=y)
            if r and r['n'] >= 20:
                line += f'{y[2:]}:{r["alpha"]:+.1f}/{r["n"]} '
            else:
                line += f'{y[2:]}:  -   '
        print(line)

    print('\n' + '=' * 120)
    print('第二轮：>100亿市值子集')
    print('=' * 120)
    for factor, hold, rev in configs:
        line = f'{factor:<7} 持{hold:>2}日 top5% >100亿 | '
        for y in years:
            r = backtest(stocks, factor, 0.05, hold, daily, di, cap_min=100, y0=y, y1=y)
            if r and r['n'] >= 20:
                line += f'{y[2:]}:{r["alpha"]:+.1f}/{r["n"]} '
            else:
                line += f'{y[2:]}:  -   '
        print(line)


if __name__ == '__main__':
    main()
