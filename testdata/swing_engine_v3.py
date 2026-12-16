"""摘桃子 v3：保留v1严格信号(49笔+1.97%) + 盘中止损 + 相关性板块 + 每日推荐。
关键修正：v2放宽信号导致954笔垃圾交易(-3%)，证明严格信号才是核心。
v3: 20日涨8% + 创60日新高 + 65%上涨占比 + 板块站上MA20，信号少而精。
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

SLIP = 0.001
COMM = 0.00025
COMM_MIN = 5.0
STAMP = 0.0005
STOP = -0.08
TRAIL = 0.08
MAX_HOLD = 60


def sma(a, p):
    out = np.full(len(a), np.nan)
    c = np.cumsum(a)
    out[p-1:] = (c[p-1:] - np.concatenate(([0.0], c[:-p]))) / p
    return out


def load():
    stocks = []
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        try:
            bars = json.load(open(fp, encoding='utf-8'))['bars']
            if len(bars) < 250:
                continue
            stocks.append({
                'sym': fp.stem, 'dates': [b[0] for b in bars],
                'cl': np.array([b[2] for b in bars], float),
                'hi': np.array([b[3] for b in bars], float),
                'lo': np.array([b[4] for b in bars], float),
                'vol': np.array([b[5] for b in bars], float),
                'etf': fp.stem[0] in ('5', '1'),
            })
        except Exception:
            continue
    return stocks


def prepare(stocks):
    for s in stocks:
        s['ma20'] = sma(s['cl'], 20)
        s['ma60'] = sma(s['cl'], 60)
        s['vma20'] = sma(s['vol'], 20)


def build_sectors(stocks):
    """相关性聚类：按最近250日收益相关性分组（比代码前缀更准）"""
    n = 250
    ret_mat = []
    for s in stocks:
        c = s['cl']
        r = c[-n+1:] / c[-n:-1] - 1
        ret_mat.append(r)
    ret_mat = np.array(ret_mat)
    norm = ret_mat / (np.linalg.norm(ret_mat, axis=1, keepdims=True) + 1e-9)
    # 用20个分散的种子（按近期收益排序取样，覆盖不同风格）
    r100 = np.array([s['cl'][-1]/s['cl'][-100] - 1 for s in stocks])
    seeds = np.argsort(r100)[::max(1, len(r100)//20)][:20]
    sim = norm @ norm[seeds].T
    sectors = defaultdict(list)
    for si, s in enumerate(stocks):
        sectors[int(np.argmax(sim[si]))].append(s)
    return sectors


def build_sector_index(sectors, dates):
    n_days = len(dates)
    out = {}
    for k, members in sectors.items():
        daily = np.zeros(n_days)
        cnt = np.zeros(n_days)
        for s in members:
            c = s['cl']
            L = min(len(c), n_days)
            r = c[1:L]/c[:L-1] - 1
            v = (r > -0.11) & (r < 0.11)
            daily[1:L] += np.where(v, r, 0)
            cnt[1:L] += v
        avg = daily / np.maximum(cnt, 1)
        out[k] = np.cumprod(np.r_[1.0, 1+avg[1:]])
    return out


def trade_exit(s, i, sidx, sma20, max_hold):
    """盘中止损：止损/追踪止盈用low触及即按止损价成交，板块转弱按收盘"""
    c = s['cl']
    entry = c[i] * (1 + SLIP)
    shares = 10000 / entry
    cost = 10000 + max(10000*COMM, COMM_MIN)
    peak = entry
    for j in range(i+1, min(i+max_hold, len(c))):
        high, low = s['hi'][j], s['lo'][j]
        # 止损：盘中最低价触及
        if low / entry - 1 <= STOP:
            px = entry * (1 + STOP) * (1 - SLIP)
            reason = '止损'
            break
        peak = max(peak, high)
        # 追踪止盈：从峰值回撤8%
        if peak > entry*1.02 and low/peak - 1 <= -TRAIL:
            px = peak * (1 - TRAIL) * (1 - SLIP)
            reason = '追踪止盈'
            break
        # 板块转弱
        if sidx[j] < sma20[j]:
            px = c[j] * (1 - SLIP)
            reason = '板块转弱'
            break
    else:
        j = min(i+max_hold, len(c)-1)
        px = c[j] * (1-SLIP)
        reason = '到期'
    gross = shares * px
    fee = max(gross*COMM, COMM_MIN)
    stamp = 0 if s['etf'] else gross*STAMP
    return j, reason, ((gross-fee-stamp)/cost - 1)*100


def find_signals(stocks, sectors, sidx, sma20, d_i):
    """严格信号：板块20日涨8%+创60日新高+站MA20；个股站MA60/MA20+放量"""
    out = []
    for k, members in sectors.items():
        if d_i < 60 or np.isnan(sma20[k][d_i]):
            continue
        idx = sidx[k]
        if not (idx[d_i]/idx[d_i-20]-1 > 0.08):
            continue
        if idx[d_i] < np.max(idx[d_i-60:d_i]):
            continue
        if idx[d_i] <= sma20[k][d_i]:
            continue
        up = sum(1 for s in members if len(s['cl'])>d_i and s['cl'][d_i]>s['cl'][d_i-1])
        if len(members) < 5 or up/len(members) < 0.65:
            continue
        for s in members:
            c, v = s['cl'], s['vol']
            if len(c) <= d_i or c[d_i] <= s['ma60'][d_i] or c[d_i] <= s['ma20'][d_i]:
                continue
            vr = v[d_i]/s['vma20'][d_i] if s['vma20'][d_i] > 0 else 0
            if vr < 1.0:
                continue
            r20 = c[d_i]/c[d_i-20]-1
            out.append((r20*min(vr, 3), s, k))
    out.sort(key=lambda x: -x[0])
    return out


def main():
    stocks = load()
    dates = sorted(set(d for s in stocks for d in s['dates']))
    prepare(stocks)
    sectors = build_sectors(stocks)
    sidx = build_sector_index(sectors, dates)
    sma20 = {k: sma(v, 20) for k, v in sidx.items()}
    print(f'{len(stocks)}只 {len(dates)}日 {len(sectors)}个聚类板块')

    print('=' * 108)
    print('摘桃子v3: 严格信号 + 盘中止损 + 相关性板块')
    print('=' * 108)
    all_t = []
    for y in ['2022','2023','2024','2025','2026']:
        trades = []
        for d_i in range(60, len(dates)-2):
            d = dates[d_i]
            if d[:4] != y:
                continue
            sigs = find_signals(stocks, sectors, sidx, sma20, d_i)
            used = set()
            for _, s, k in sigs[:20]:
                if k in used:
                    continue
                used.add(k)
                si, reason, ret = trade_exit(s, d_i, sidx[k], sma20[k], MAX_HOLD)
                trades.append({'ret': ret, 'reason': reason})
        all_t.extend(trades)
        if not trades:
            print(f'{y}: 空仓')
            continue
        a = np.array([t['ret'] for t in trades])
        w, l = a[a>0], a[a<=0]
        print(f'{y}: {len(a):>3}笔 胜率{len(w)/len(a)*100:>5.1f}% 均{a.mean():>+6.2f}% '
              f'合计{a.sum():>+7.0f} 盈亏比{w.mean()/abs(l.mean()) if len(w) and len(l) and l.mean()!=0 else 0:.2f}')
    if all_t:
        a = np.array([t['ret'] for t in all_t])
        print('-' * 108)
        print(f'合计 {len(a)}笔 胜率{np.sum(a>0)/len(a)*100:.1f}% 均{a.mean():.2f}% '
              f'最好{a.max():.1f}% 最差{a.min():.1f}%')

    # 今日推荐
    print('\n' + '=' * 108)
    print('每日推荐（最新交易日）')
    print('=' * 108)
    d_i = len(dates)-1
    sigs = find_signals(stocks, sectors, sidx, sma20, d_i)
    used, recs = set(), []
    for score, s, k in sigs:
        if k in used:
            continue
        used.add(k)
        recs.append((s, k, score))
        if len(recs) >= 5:
            break
    print(f'{dates[d_i]} 信号{len(sigs)}个 推荐{len(recs)}只')
    for s, k, score in recs:
        c = s['cl']
        print(f"  {s['sym']}  板块{k:>2}  20日涨{(c[d_i]/c[d_i-20]-1)*100:+.1f}% "
              f"量比{s['vol'][d_i]/s['vma20'][d_i]:.1f}  现价{c[d_i]:.2f}  评分{score:.2f}")
    if not recs:
        print('  无信号 → 空仓等待（这就是策略的一部分）')


if __name__ == '__main__':
    main()
