"""两阶段选股：初筛(5年全正形态) + 横截面排序精选 → 每日推荐3~5只。
阶段1 初筛候选（数据搜索确认5/5年alpha为正）:
  S1: 价<MA5 AND MACD金叉
  S2: 价<MA20 AND MACD金叉
  S3: 空头排列 AND DIF>DEA
  S4: MACD金叉 AND 回踩MA20
  S5: MACD金叉 AND 均线发散
阶段2 排序因子（同样只用MA/MACD，测试哪个排序能放大alpha）:
  R1: MACD柱强度 (dif-dea)/close
  R2: 均线收敛度 -(max|ma-ma|)/close（越粘合越优先）
  R3: 乖离率 close/ma20-1（越超跌越优先）
  R4: DIF回升速度 dif - prev_dif
  R5: 综合 R1+R2+R3 等权排名
验证：每天从初筛结果中排序取Top3/Top5，持有10/20日，逐年alpha+t值。
输出：5年回测 + 最新交易日推荐。
"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives,
                            market_beta, SLIP, COMM, COMM_MIN, STAMP)


def rank_factor(name, close, ma5, ma10, ma20, dif, dea):
    prev = lambda a: np.r_[np.full((1, a.shape[1]), np.nan, a.datype if False else a.dtype), a[:-1]]
    pd, pe = prev(dif), prev(dea)
    spread = np.maximum.reduce([abs(ma5-ma10), abs(ma10-ma20), abs(ma5-ma20)])/close
    if name == 'R1_MACD柱':
        return np.abs(dif-dea)/close
    if name == 'R2_均线收敛':
        return -spread
    if name == 'R3_超跌乖离':
        return -(close/ma20-1)
    if name == 'R4_DIF回升':
        return dif-pd
    if name == 'R5_综合':
        # 三者各自标准化后求和
        def z(x):
            m = np.nanmean(x); s = np.nanstd(x)
            return (x-m)/(s+1e-9)
        return z(np.abs(dif-dea)/close) + z(-spread) + z(-(close/ma20-1))
    raise ValueError(name)


def evaluate_screen(mask, rank, dates, close, market, topk, hold, years):
    D, N = close.shape
    fut = np.full_like(close, np.nan)
    fut[:D-hold] = close[hold:]/close[:D-hold]-1
    mkt = np.full(D, np.nan)
    for i in range(D-hold):
        mkt[i] = np.prod(1+market[i+1:i+hold+1])-1
    net = fut - 2*SLIP - 0.001
    alpha = net - mkt[:, None]

    result = {}
    for y in years:
        ymask = np.array([d[:4] == y for d in dates])
        all_a = []
        for gi in range(20, D-hold):
            if not ymask[gi]: continue
            idx = np.where(mask[gi] & ~np.isnan(rank[gi]))[0]
            if len(idx) == 0: continue
            top = idx[np.argsort(-rank[gi, idx])[:topk]]
            all_a.extend(alpha[gi, top])
        a = np.array([x for x in all_a if not np.isnan(x)])
        if len(a) >= 20:
            result[y] = (a.mean(), len(a), a.mean()/(a.std()/np.sqrt(len(a))) if a.std()>0 else 0)
        else:
            result[y] = (0, 0, 0)
    return result


def recommend(mask, rank, dates, close, ma20, dif, dea, syms, topk=5):
    gi = len(dates)-1
    idx = np.where(mask[gi] & ~np.isnan(rank[gi]))[0]
    if len(idx) == 0:
        print(f'{dates[gi]}: 今日初筛无信号 → 空仓')
        return
    top = idx[np.argsort(-rank[gi, idx])[:topk]]
    print(f'{dates[gi]}: 初筛{len(idx)}只, 推荐Top{len(top)}')
    for si in top:
        print(f'  {syms[si]}  现价{close[gi,si]:.2f}  MA20乖离{(close[gi,si]/ma20[gi,si]-1)*100:+.1f}%  '
              f'MACD柱{(dif[gi,si]-dea[gi,si]):.3f}')


def main():
    print('加载...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    market = market_beta(close)
    years = ['2022', '2023', '2024', '2025', '2026']

    screens = {
        'S1 价<MA5+MACD金叉': prim['价<MA5']&prim['MACD金叉'],
        'S2 价<MA20+MACD金叉': prim['价<MA20']&prim['MACD金叉'],
        'S3 空头排列+DIF>DEA': prim['空头排列5<10<20']&prim['DIF>DEA'],
        'S4 MACD金叉+回踩MA20': prim['MACD金叉']&prim['回踩MA20'],
        'S5 MACD金叉+均线发散': prim['MACD金叉']&prim['均线发散'],
    }
    ranks = {n: rank_factor(n, close, ma5, ma10, ma20, dif, dea)
             for n in ['R1_MACD柱','R2_均线收敛','R3_超跌乖离','R4_DIF回升','R5_综合']}

    print('两阶段回测...\n')
    results = []
    for sn, smask in screens.items():
        for rn, rank in ranks.items():
            for topk in (3, 5):
                for hold in (10, 20):
                    r = evaluate_screen(smask, rank, dates, close, market, topk, hold, years)
                    vals = [r[y][0] for y in years]
                    n = sum(r[y][1] for y in years)
                    pos = sum(1 for v in vals if v > 0)
                    if n >= 100 and pos >= 4:
                        results.append((sum(vals)/5, pos, n, hold, sn, rn, topk, vals))
    results.sort(reverse=True)
    print(f'筛出 {len(results)} 个「≥4/5年正alpha」的组合')
    print('='*125)
    print(f"{'均alpha':>9}{'正年':>5}{'笔数':>7}{'持有':>5}  初筛 × 排序因子 × TopK")
    for avg, pos, n, hold, sn, rn, topk, vals in results[:30]:
        print(f'{avg:>+8.3f}%{pos:>3}/5{n:>7}{hold:>4}日  {sn} × {rn} × Top{topk}')
        print('        逐年: ' + ' '.join(f'{y[2:]}:{v:+.3f}%' for y,v in zip(years,vals)))
    print('='*125)
    if results:
        best = results[0]
        print(f'\n最佳组合: {best[4]} × {best[5]} × Top{best[6]} × 持{best[3]}日')
        recommend(screens[best[4]], ranks[best[5]], dates, close, ma20, dif, dea, syms, best[6])


if __name__ == '__main__': main()
