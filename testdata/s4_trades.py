"""输出S4最佳组合(金叉+回踩MA20×综合Top5×持20日)的每一笔真实交易明细。
与净值曲线完全同口径：10万本金，每笔1万，名额5个，持20日，滑点+佣金+印花税。
"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives, SLIP, COMM, COMM_MIN)
from two_stage import rank_factor


def main():
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mask = prim['MACD金叉'] & prim['回踩MA20']
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    D, N = close.shape
    TOPK, HOLD = 5, 20

    cash = 100000.0
    positions = []
    trades = []
    for gi in range(60, D-1):
        # 卖出到期
        rem = []
        for p in positions:
            bi, si_, shares, cost = p
            if gi >= bi + HOLD:
                if not np.isnan(close[gi, si_]):
                    gross = shares*close[gi, si_]*(1-SLIP)
                    fee = max(gross*COMM, COMM_MIN)
                    stamp = gross*0.0005 if not etf[si_] else 0
                    proceeds = gross-fee-stamp
                    cash += proceeds
                    trades.append({'buy': dates[bi], 'sell': dates[gi], 'sym': syms[si_],
                                   'bp': close[bi, si_]*(1+SLIP), 'sp': close[gi, si_]*(1-SLIP),
                                   'days': gi-bi, 'pnl': proceeds-cost,
                                   'ret': (proceeds-cost)/cost*100})
            else:
                rem.append(p)
        positions = rem
        # 开新仓
        slots = TOPK - len(positions)
        if slots > 0 and cash >= 10000:
            idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
            if len(idx):
                top = idx[np.argsort(-rank[gi, idx])[:slots]]
                for si_ in top:
                    if cash < 10000: break
                    entry = close[gi, si_]*(1+SLIP)
                    shares = 10000/entry
                    cost = 10000 + max(10000*COMM, COMM_MIN)
                    cash -= cost
                    positions.append((gi, int(si_), shares, cost))

    print(f'S4最佳组合: MACD金叉+回踩MA20 × 综合排序Top5 × 持20日')
    print(f'共 {len(trades)} 笔交易\n')
    for y in ['2022','2023','2024','2025','2026']:
        yt = [t for t in trades if t['buy'][:4]==y]
        if not yt: continue
        print('='*115)
        print(f'{y} 年: {len(yt)} 笔')
        print(f"{'买点':<12}{'代码':<9}{'买入价':>9}{'卖出日':<12}{'卖出价':>9}{'天数':>5}{'盈亏(元)':>11}{'收益率':>9}")
        print('-'*115)
        for t in yt:
            print(f"{t['buy']:<12}{t['sym']:<9}{t['bp']:>9.2f}{t['sell']:<12}{t['sp']:>9.2f}"
                  f"{t['days']:>5}{t['pnl']:>+11.2f}{t['ret']:>+8.2f}%")
        p = np.array([t['pnl'] for t in yt])
        print(f"  小计: {p.sum():+.2f}元  胜率{np.sum(p>0)/len(p)*100:.1f}%  均{p.mean():+.2f}元/笔")

    print('='*115)
    p = np.array([t['pnl'] for t in trades])
    print(f'5年合计 {len(trades)}笔 总{p.sum():+.2f}元 胜率{np.sum(p>0)/len(p)*100:.1f}%')
    print('\n盈利Top10:')
    for t in sorted(trades, key=lambda x:-x['pnl'])[:10]:
        print(f"  {t['buy']} {t['sym']} {t['ret']:+.1f}% ({t['pnl']:+.0f}元) 持{t['days']}日 → {t['sell']}")
    print('\n亏损Top10:')
    for t in sorted(trades, key=lambda x:x['pnl'])[:10]:
        print(f"  {t['buy']} {t['sym']} {t['ret']:+.1f}% ({t['pnl']:+.0f}元) 持{t['days']}日 → {t['sell']}")


if __name__=='__main__': main()
