"""最终定稿模型：MACD金叉+回踩MA20 初筛 → 综合排序Top5 → 涨15%卖半 → 剩余第20日清仓。
输出：完整买卖明细(txt) + 今日推荐Top5 + 最终净值统计。
成本：滑点0.1% + 佣金万2.5(最低5元) + 印花税0.05%(卖出,ETF免)。
"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives,
                            market_beta, SLIP, COMM, COMM_MIN, STAMP)
from two_stage import rank_factor

INIT = 100000
TOPK = 5
HOLD = 20
PARTIAL_TP = 0.15
PARTIAL_FRAC = 0.5


def sell_proceeds(sh, px, is_etf):
    gross = sh * px * (1 - SLIP)
    fee = max(gross * COMM, COMM_MIN)
    stamp = 0.0 if is_etf else gross * STAMP
    return gross - fee - stamp


def backtest(dates, close, high, etf, syms, mask, rank):
    D, N = close.shape
    cash = float(INIT)
    positions = []
    trades = []
    equity = []
    for gi in range(60, D):
        remain = []
        for p in positions:
            si = p['si']
            if np.isnan(close[gi, si]):
                if gi >= p['bi'] + HOLD:
                    px = p['last']
                    proceeds = sell_proceeds(p['shares'], px, etf[si])
                    p['exit'] = (dates[gi], px, proceeds - p['cost'], gi - p['bi'])
                    cash += proceeds
                    trades.append(p)
                else:
                    remain.append(p)
                continue
            px = close[gi, si]
            p['last'] = px
            # 涨15%卖一半（盘中触及目标价成交）
            if (not p['partial_done'] and not np.isnan(high[gi, si])
                    and high[gi, si] >= p['entry'] * (1 + PARTIAL_TP)):
                sp = p['entry'] * (1 + PARTIAL_TP)
                sh = p['shares'] * PARTIAL_FRAC
                cp = p['cost'] * PARTIAL_FRAC
                proceeds = sell_proceeds(sh, sp, etf[si])
                p['partial'] = (dates[gi], sp, proceeds - cp)
                cash += proceeds
                p['shares'] -= sh
                p['cost'] -= cp
                p['partial_done'] = True
            # 第20日清仓剩余
            if gi >= p['bi'] + HOLD:
                proceeds = sell_proceeds(p['shares'], px, etf[si])
                p['exit'] = (dates[gi], px, proceeds - p['cost'], gi - p['bi'])
                cash += proceeds
                trades.append(p)
            else:
                remain.append(p)
        positions = remain

        slots = TOPK - len(positions)
        if slots > 0 and gi < D - 1 and cash >= 10000:
            idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi, idx])[:slots]]:
                    if cash < 10000:
                        break
                    si_ = int(si_)
                    entry = close[gi, si_] * (1 + SLIP)
                    cost = 10000 + max(10000 * COMM, COMM_MIN)
                    cash -= cost
                    positions.append(dict(bi=gi, si=si_, sym=syms[si_],
                                          entry=entry, shares=10000 / entry,
                                          cost=cost, last=entry,
                                          partial=None, partial_done=False, exit=None))
        mv = cash
        for p in positions:
            px = close[gi, p['si']]
            if not np.isnan(px):
                mv += p['shares'] * px
        equity.append(mv)
    return trades, np.array(equity)


def export_trades(trades, dates):
    path = 'testdata/final_trades.txt'
    init_cost = 10000 + max(10000 * COMM, COMM_MIN)
    with open(path, 'w', encoding='utf-8') as f:
        f.write('最终定稿模型 完整买卖明细\n')
        f.write('规则: MACD金叉+回踩MA20 → 综合排序Top5 → 涨15%卖半 → 剩余第20日清仓\n')
        f.write('每笔独立按1万元结算；成本: 滑点0.1%+佣金万2.5(最低5元)+印花税0.05%(卖出,ETF免)\n')
        hdr = (f"{'#':<5} {'买点':<12} {'代码':<8} {'买入价':>8}  "
               f"{'半仓卖日':<12} {'半仓价':>8} {'半仓盈亏':>9}  "
               f"{'清仓日':<12} {'清仓价':>8} {'清仓盈亏':>9}  "
               f"{'天数':>4} {'总盈亏':>10} {'收益率':>9}  {'类型'}")
        f.write('=' * len(hdr.encode('gbk')) + '\n')
        f.write(hdr + '\n')
        f.write('-' * len(hdr.encode('gbk')) + '\n')
        tot = 0.0
        for n, p in enumerate(trades, 1):
            part, ex = p['partial'], p['exit']
            pd_ = part[0] if part else '-'
            pp = f"{part[1]:.2f}" if part else '-'
            ppl = part[2] if part else 0.0
            ppl_s = f"{part[2]:+.0f}" if part else '-'
            total_pl = ppl + ex[2]
            tot += total_pl
            ret = total_pl / init_cost * 100
            typ = '分批+持有' if part else '持有到期'
            f.write(f"{n:<5} {dates[p['bi']]:<12} {p['sym']:<8} {p['entry']:>8.2f}  "
                    f"{pd_:<12} {pp:>8} {ppl_s:>9}  "
                    f"{ex[0]:<12} {ex[1]:>8.2f} {ex[2]:>+9.0f}  "
                    f"{ex[3]:>4} {total_pl:>+10.0f} {ret:>+8.2f}%  {typ}\n")
        f.write('=' * len(hdr.encode('gbk')) + '\n')
        wins = sum(1 for p in trades
                   if ((p['partial'][2] if p['partial'] else 0) + p['exit'][2]) > 0)
        f.write(f'合计 {len(trades)} 笔  总盈亏 {tot:+.0f} 元  胜率 {wins/len(trades)*100:.1f}%\n')
    return path, tot, wins / len(trades) * 100


def recommend(dates, close, ma5, ma10, ma20, dif, dea, syms, mask, rank, topk=5):
    gi = len(dates) - 1
    idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
    print(f'\n今日推荐 {dates[gi]}')
    if len(idx) == 0:
        print('  初筛无信号 → 空仓')
        return
    top = idx[np.argsort(-rank[gi, idx])[:topk]]
    print(f'  初筛{len(idx)}只，取综合排序Top{len(top)}')
    for k, si in enumerate(top, 1):
        print(f"  {k}. {syms[si]}  现价{close[gi,si]:.2f}  "
              f"MA20乖离{(close[gi,si]/ma20[gi,si]-1)*100:+.1f}%  "
              f"MACD柱{(dif[gi,si]-dea[gi,si]):.4f}  综合评分{rank[gi,si]:+.2f}")


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mask = prim['MACD金叉'] & prim['回踩MA20']
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    years = ['2022', '2023', '2024', '2025', '2026']

    trades, eq = backtest(dates, close, high, etf, syms, mask, rank)
    path, tot, win = export_trades(trades, dates)
    print(f'完整明细已导出: {path} ({len(trades)}笔, 总盈亏{tot:+.0f}元, 胜率{win:.1f}%)')

    rets = np.diff(eq) / eq[:-1]
    sharpe = rets.mean() / (rets.std() + 1e-9) * np.sqrt(252) if rets.std() > 0 else 0
    mdd = (eq / np.maximum.accumulate(eq) - 1).min()
    start = next(i for i, d in enumerate(dates) if d[:4] == years[0])
    end = max(i for i, d in enumerate(dates) if d[:4] == years[-1])
    mkt = market_beta(close)
    bench = INIT * np.cumprod(1 + mkt[60:len(dates)])
    print(f'\n最终净值: 10万 → {eq[-1]:,.0f}元 收益{eq[-1]/INIT-1:+.1%} '
          f'夏普{sharpe:.2f} 最大回撤{mdd*100:.1f}% 基准{bench[-1]/INIT-1:+.1%}')
    eq_dates = dates[60:len(dates)]
    print('年度:', ' '.join(
        f'{y} {(eq[np.array([d[:4]==y for d in eq_dates])][-1]/eq[np.array([d[:4]==y for d in eq_dates])][0]-1)*100:+.1f}%'
        for y in years if np.sum([d[:4] == y for d in eq_dates]) > 1))

    recommend(dates, close, ma5, ma10, ma20, dif, dea, syms, mask, rank, TOPK)


if __name__ == '__main__':
    main()
