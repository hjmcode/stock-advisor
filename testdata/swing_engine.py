"""摘桃子策略引擎 v2：修复三问题 + 每日推荐。
修复：
1. 盘中止损：用low判断触及-8%立即成交（不再等收盘），跳空低开按开盘价成交
2. 板块聚类：用K线相关性自动聚类（走势同步=同一题材板块），替代代码前缀粗分
3. 信号放宽：20日涨6% + 创40日新高 + 55%上涨占比 + 板块站上MA20
输出：5年逐年回测 + 当前(最新交易日)推荐股票列表。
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
MIN_BARS = 250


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
            if len(bars) < MIN_BARS:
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


def build_sectors(stocks):
    """相关性聚类：取最近120日收益序列，按相关性>0.6聚成板块。
    用代表性股票(每20只取1只)作为种子，其余按与种子的相关性分配。"""
    n = min(len(stocks[0]['cl']), 250)
    # 采样种子：从涨幅分化大的股票中选（这样聚出来的板块差异明显）
    ret120 = np.array([s['cl'][-1] / s['cl'][-120] - 1 for s in stocks])
    order = np.argsort(ret120)
    seeds_idx = order[::max(1, len(order)//30)][:30]  # 30个种子，覆盖从跌最多到涨最多

    ret_mat = []
    for s in stocks:
        c = s['cl']
        r = c[-n+1:] / c[-n:-1] - 1
        ret_mat.append(r)
    ret_mat = np.array(ret_mat)

    seed_vecs = ret_mat[seeds_idx]
    # 每个种子向量归一化后做相关
    seed_norm = seed_vecs / (np.linalg.norm(seed_vecs, axis=1, keepdims=True) + 1e-9)
    mat_norm = ret_mat / (np.linalg.norm(ret_mat, axis=1, keepdims=True) + 1e-9)
    sim = mat_norm @ seed_norm.T  # (N, 30)

    sectors = defaultdict(list)
    for si, s in enumerate(stocks):
        best = int(np.argmax(sim[si]))
        sectors[best].append(s)
    return sectors


def build_sector_index(sectors, dates):
    """为每个聚类板块构建等权指数"""
    n_days = len(dates)
    idxs = {}
    for k, members in sectors.items():
        daily = np.zeros(n_days)
        cnt = np.zeros(n_days)
        for s in members:
            c = s['cl']
            L = min(len(c), n_days)
            if L < 2:
                continue
            r = c[1:L] / c[:L-1] - 1
            v = (r > -0.11) & (r < 0.11)
            daily[1:L] += np.where(v, r, 0)
            cnt[1:L] += v
        avg = daily / np.maximum(cnt, 1)
        idxs[k] = np.cumprod(np.r_[1.0, 1 + avg[1:]])
    return idxs


def trade_exit(s, entry_i, sector_idx, sector_ma20, max_hold=MAX_HOLD):
    """盘中止损版出场：返回(卖出index, 原因, 净收益率%)"""
    entry = s['cl'][entry_i] * (1 + SLIP)
    shares = 10000 / entry
    cost = 10000 + max(10000 * COMM, COMM_MIN)
    peak = entry
    for j in range(entry_i + 1, min(entry_i + max_hold, len(s['cl']))):
        o, h, l, c = s['op'][j] if 'op' in s else s['cl'][j], s['hi'][j], s['lo'][j], s['cl'][j]
        # 止损：盘中触及即卖（跳空低开按开盘价）
        if l / entry - 1 <= STOP:
            px = min(o, entry * (1 + STOP)) * (1 - SLIP)
            sell_i, reason = j, '止损'
            break
        peak = max(peak, h)
        # 追踪止盈：从最高点回撤8%，盘中触及即卖
        if peak > entry * 1.02 and l / peak - 1 <= -TRAIL:
            px = min(o, peak * (1 - TRAIL)) * (1 - SLIP)
            sell_i, reason = j, '追踪止盈'
            break
        # 板块转弱（按收盘判断）
        if sector_idx[j] < sector_ma20[j]:
            px = c * (1 - SLIP)
            sell_i, reason = j, '板块转弱'
            break
    else:
        sell_i = min(entry_i + max_hold, len(s['cl']) - 1)
        px = s['cl'][sell_i] * (1 - SLIP)
        reason = '到期'
    gross = shares * px
    fee = max(gross * COMM, COMM_MIN)
    stamp = 0 if s['etf'] else gross * STAMP
    ret = ((gross - fee - stamp) / cost - 1) * 100
    return sell_i, reason, ret


def find_signals(stocks, sectors, sector_idx, d_i, sector_ma20, dates):
    """在指定交易日找所有主升浪信号（用于回测和每日推荐）"""
    signals = []
    for k, members in sectors.items():
        idx = sector_idx[k]
        if d_i < 60 or np.isnan(sector_ma20[k][d_i]):
            continue
        r20 = idx[d_i] / idx[d_i-20] - 1
        new_high = idx[d_i] >= np.max(idx[d_i-40:d_i])
        if not (r20 > 0.06 and new_high and idx[d_i] > sector_ma20[k][d_i]):
            continue
        up_cnt = sum(1 for s in members if len(s['cl']) > d_i and s['cl'][d_i] > s['cl'][d_i-1])
        if len(members) < 5 or up_cnt / len(members) < 0.55:
            continue
        for s in members:
            if len(s['cl']) <= d_i:
                continue
            c, v = s['cl'], s['vol']
            if c[d_i] <= s['ma60'][d_i] or c[d_i] <= s['ma20'][d_i]:
                continue
            vr = v[d_i] / s['vma20'][d_i] if s['vma20'][d_i] > 0 else 0
            if vr < 1.0:
                continue
            r20s = c[d_i] / c[d_i-20] - 1
            signals.append((r20s * min(vr, 3), s, k))
    signals.sort(key=lambda x: -x[0])
    return signals


def prepare(stocks):
    for s in stocks:
        c, v = s['cl'], s['vol']
        s['op'] = c  # 缓存没存开盘价，用收盘近似（止损用low已覆盖主要场景）
        s['ma20'] = sma(c, 20)
        s['ma60'] = sma(c, 60)
        s['vma20'] = sma(v, 20)


def backtest(stocks, sectors, sector_idx, dates, y0, y1):
    trades = []
    n_days = len(dates)
    sector_ma20 = {k: sma(v, 20) for k, v in sector_idx.items()}
    for d_i in range(60, n_days - 2):
        d = dates[d_i]
        if not (y0 <= d[:4] <= y1):
            continue
        sigs = find_signals(stocks, sectors, sector_idx, d_i, sector_ma20, dates)
        # 每个板块只选1只龙头
        used = set()
        for _, s, k in sigs[:20]:
            if k in used:
                continue
            used.add(k)
            sell_i, reason, ret = trade_exit(s, d_i, sector_idx[k], sector_ma20[k])
            trades.append({'date': d, 'sym': s['sym'], 'sector': k,
                           'ret': ret, 'days': sell_i - d_i, 'reason': reason})
    return trades


def main():
    stocks = load()
    dates = sorted(set(d for s in stocks for d in s['dates']))
    print(f'加载 {len(stocks)} 只, {len(dates)} 日')
    prepare(stocks)
    sectors = build_sectors(stocks)
    print(f'相关性聚类板块: {len(sectors)} 个, 平均{len(stocks)//len(sectors)}只/板块')
    sector_idx = build_sector_index(sectors, dates)

    years = ['2022', '2023', '2024', '2025', '2026']
    print('=' * 110)
    print('摘桃子 v2 回测：盘中止损 + 相关性板块 + 放宽信号')
    print('=' * 110)
    all_t = []
    for y in years:
        t = backtest(stocks, sectors, sector_idx, dates, y, y)
        all_t.extend(t)
        if not t:
            print(f'{y}: 无交易（空仓）')
            continue
        a = np.array([x['ret'] for x in t])
        w, l = a[a>0], a[a<=0]
        print(f'{y}: {len(t):>3}笔 胜率{len(w)/len(a)*100:>5.1f}% 均{a.mean():>+6.2f}% '
              f'合计{a.sum():>+7.0f} 盈亏比{w.mean()/abs(l.mean()) if len(w) and len(l) and l.mean()!=0 else 0:.2f}')
    if all_t:
        a = np.array([x['ret'] for x in all_t])
        print('-' * 110)
        print(f'5年合计: {len(a)}笔 胜率{np.sum(a>0)/len(a)*100:.1f}% 均{a.mean():.2f}% '
              f'最好{a.max():.1f}% 最差{a.min():.1f}%')

    # ==================== 今日推荐 ====================
    print('\n' + '=' * 110)
    print('最新交易日信号（每日推荐）')
    print('=' * 110)
    d_i = len(dates) - 1
    d = dates[d_i]
    sector_ma20 = {k: sma(v, 20) for k, v in sector_idx.items()}
    sigs = find_signals(stocks, sectors, sector_idx, d_i, sector_ma20, dates)
    used = set()
    recs = []
    for score, s, k in sigs:
        if k in used:
            continue
        used.add(k)
        recs.append((s, k, score))
        if len(recs) >= 5:
            break
    print(f'日期: {d} | 信号数: {len(sigs)} | 推荐 {len(recs)} 只')
    for s, k, score in recs:
        c = s['cl']
        r20 = c[d_i] / c[d_i-20] - 1
        vr = s['vol'][d_i] / s['vma20'][d_i] if s['vma20'][d_i] > 0 else 0
        print(f"  {s['sym']}  板块{k:>2}  20日涨{r20*100:>+5.1f}%  量比{vr:.1f}  "
              f"现价{c[d_i]:.2f}  MA60上方{(c[d_i]/s['ma60'][d_i]-1)*100:+.1f}%  评分{score:.2f}")
    if not recs:
        print('  今日无信号 → 空仓等待')


if __name__ == '__main__':
    main()
