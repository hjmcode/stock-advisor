"""三条路对比：
路1: 大盘择时过滤(全市场等权20日均线代理) + RSI30反弹/深跌反弹
路2: 趋势跟踪(站上MA60/均线多头/创新高 + 放量) + 止损
路3: 基准对照组(随机买入 / 买入持有20日) —— 量化"承认现实"的基准
所有策略逐月拆解, 17个月完整数据, 每笔1万含成本。
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.path.insert(0, 'testdata')
sys.stdout.reconfigure(encoding='utf-8')
from strategy_miner import (Stock, sma, simulate, sig_rsi30, sig_deep_dd,
                            AMOUNT, SLIP, COMM, COMM_MIN, STAMP)

stocks = []
meta = json.load(open('data/stock-meta.json', encoding='utf-8'))['stocks']
for fp in sorted(Path('data/kline-cache').glob('*.json')):
    sym = fp.stem
    try:
        bars = [b for b in json.load(open(fp, encoding='utf-8'))['bars'] if b[0] >= '2025-06-01']
        if len(bars) >= 90:
            stocks.append(Stock(sym, bars, meta.get(sym, {}).get('totalCapYi', 0)))
    except Exception:
        continue
print(f'加载 {len(stocks)} 只')

# ---------------------------------------------------------------- 路1: 大盘代理(全市场等权收益)
# 用每只股票日收益等权平均 -> 累积指数 -> MA20, 指数在MA20上方=大盘多头, 否则空仓
all_dates = sorted(set(d for s in stocks for d in s.dates))
date_idx = {d: i for i, d in enumerate(all_dates)}
mkt_sum = np.zeros(len(all_dates))
mkt_cnt = np.zeros(len(all_dates))
for s in stocks:
    for i in range(1, len(s.cl)):
        di = date_idx.get(s.dates[i])
        if di is None:
            continue
        ret = s.cl[i] / s.cl[i-1] - 1
        if -0.11 < ret < 0.11:  # 剔除异常
            mkt_sum[di] += ret
            mkt_cnt[di] += 1
daily = mkt_sum / np.maximum(mkt_cnt, 1)
equity = np.cumprod(1 + daily)
mkt_ma20 = sma(equity, 20)
mkt_bull = {d: bool(equity[i] > mkt_ma20[i]) for i, d in enumerate(all_dates)
            if not np.isnan(mkt_ma20[i])}
print(f'大盘代理: {len(all_dates)}日, 多头占比 {sum(mkt_bull.values())/len(mkt_bull)*100:.1f}%')


def run_filtered(name, sig_fn, rule, cap_min, use_market=True):
    by_month = defaultdict(list)
    skipped = 0
    for s in stocks:
        if cap_min > 0 and s.cap < cap_min:
            continue
        mask = sig_fn(s)
        for i in np.where(mask)[0]:
            if i <= 60 or i + 1 >= len(s.cl):
                continue
            if use_market and not mkt_bull.get(s.dates[i], False):
                skipped += 1
                continue
            ret = simulate(s, [i], rule)
            if ret:
                by_month[s.dates[i][:7]].append(ret[0])
    a = np.array([x for v in by_month.values() for x in v])
    if len(a) == 0:
        print(f'{name}: 无交易')
        return
    print(f'{name}: {len(a)}笔 胜率{len(a[a>0])/len(a)*100:.1f}% 均{a.mean():.2f}% '
          f'合计{a.sum():.0f} (过滤掉{skipped}次)')
    return by_month


def show_months(by_month, title):
    print('  ' + '-' * 78)
    print(f"  {title}")
    for m in sorted(by_month):
        a = np.array(by_month[m])
        w = a[a > 0]
        print(f'  {m}  {len(a):>5}笔 胜率{len(w)/len(a)*100:>5.1f}% 均{a.mean():>7.2f}% 总{a.sum():>9.0f}')


print('\n' + '=' * 100)
print('路1: 大盘择时过滤(全市场等权指数在MA20上方才开仓)')
print('=' * 100)
b1 = run_filtered('RSI30反弹+H20+择时', sig_rsi30, 'H20', 0)
b2 = run_filtered('深跌20%反弹+H20+择时', sig_deep_dd, 'H20', 0)
b3 = run_filtered('深跌20%反弹+H20+择时+>100亿', sig_deep_dd, 'H20', 100)
if b1:
    show_months(b1, 'RSI30反弹+H20+择时 逐月')

print('\n' + '=' * 100)
print('路2: 趋势跟踪(追涨, 不是抄底)')
print('=' * 100)


def sig_above_ma60_vol(s):
    return ((s.cl > s.ma60) & (s.ma5 > s.ma20) & (s.vol > s.vma20 * 1.5)
            & (s.rsi < 75) & (np.roll(s.cl, 1) <= np.roll(s.ma60, 1)))


def sig_breakout20(s):
    high20 = np.full(len(s.cl), np.nan)
    for i in range(20, len(s.cl)):
        high20[i] = s.hi[i-20:i].max()
    return (s.cl > high20) & (s.vol > s.vma20 * 1.3) & (s.ma5 > s.ma60)


def sig_strong_trend(s):
    return (s.cl > s.ma60) & (s.ma20 > s.ma60) & (s.rsi > 50) & (s.rsi < 70) & (s.cl > s.ma5)


t1 = run_filtered('站上MA60+放量+H20', sig_above_ma60_vol, 'H20', 0)
t2 = run_filtered('突破20日高点+放量+H20', sig_breakout20, 'H20', 0)
t3 = run_filtered('强趋势(MA多头RSI50-70)+H20', sig_strong_trend, 'H20', 0)
t4 = run_filtered('站上MA60+放量+TP15SL10', sig_above_ma60_vol, 'TP15SL10', 0)
t5 = run_filtered('突破20日高点+放量+TP15SL10', sig_breakout20, 'TP15SL10', 0)
t6 = run_filtered('站上MA60+放量+H20+择时', sig_above_ma60_vol, 'H20', 0, True)
t7 = run_filtered('突破20日高点+放量+H20+择时', sig_breakout20, 'H20', 0, True)
if t1:
    show_months(t1, '站上MA60+放量+H20 逐月')
if t5:
    show_months(t5, '突破20日高点+放量+TP15SL10 逐月')

print('\n' + '=' * 100)
print('路3: 基准对照(无脑随机/无脑持有)')
print('=' * 100)
rng = np.random.default_rng(42)
rand_rets = []
hold_rets = []
for s in stocks:
    idx = rng.choice(np.arange(60, len(s.cl) - 25), size=min(3, max(0, len(s.cl) - 85)), replace=False)
    for i in idx:
        r = simulate(s, [i], 'H20')
        if r:
            rand_rets.append(r[0])
    hold_rets.extend(simulate(s, list(range(60, len(s.cl) - 25, 20)), 'H20'))
r = np.array(rand_rets)
h = np.array(hold_rets)
print(f'随机买入+H20: {len(r)}笔 胜率{np.sum(r>0)/len(r)*100:.1f}% 均{r.mean():.2f}% '
      f'合计{r.sum():.0f}')
print(f'全时段每20日买入+H20: {len(h)}笔 胜率{np.sum(h>0)/len(h)*100:.1f}% 均{h.mean():.2f}% '
      f'合计{h.sum():.0f}')
