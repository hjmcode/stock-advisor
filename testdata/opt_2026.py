"""针对2026优化：降低分批止盈阈值/延长持有/加市场宽度过滤，全周期+2026双口径对比。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives,
                            market_beta, SLIP, COMM, COMM_MIN, STAMP)
from two_stage import rank_factor

INIT = 100000
TOPK = 5
ALL_YEARS = ['2022', '2023', '2024', '2025', '2026']


def sell_proceeds(sh, px, is_etf):
    gross = sh * px * (1 - SLIP)
    fee = max(gross * COMM, COMM_MIN)
    stamp = 0.0 if is_etf else gross * STAMP
    return gross - fee - stamp


def run(mask, rank, dates, close, high, low, etf, syms, label,
        partial_tp=0.15, hold=20, min_breadth=None, ma20=None,
        trend_stop=None, start_year='2022'):
    D, N = close.shape
    # 市场宽度过滤：站上MA20占比低于阈值当天不开新仓
    breadth = np.nanmean(close > ma20, axis=1) if ma20 is not None else np.ones(D)
    start = next(i for i, d in enumerate(dates) if d[:4] == start_year)
    end = len(dates) - 1
    cash = float(INIT)
    positions = []
    equity = []
    for gi in range(start, end + 1):
        remain = []
        for p in positions:
            si = p['si']
            if np.isnan(close[gi, si]):
                if gi >= p['bi'] + hold:
                    cash += sell_proceeds(p['shares'], p['last'], etf[si])
                else:
                    remain.append(p)
                continue
            px = close[gi, si]
            if not p['partial_done'] and not np.isnan(high[gi, si]) \
                    and high[gi, si] >= p['entry'] * (1 + partial_tp):
                sp = p['entry'] * (1 + partial_tp)
                sh, cp = p['shares'] * .5, p['cost'] * .5
                cash += sell_proceeds(sh, sp, etf[si])
                p['shares'] -= sh
                p['cost'] -= cp
                p['partial_done'] = True
            stop = False
            if trend_stop == 'ma20' and not np.isnan(ma20[gi, si]) and px < ma20[gi, si] \
                    and gi >= p['bi'] + 5:
                stop = True
            if stop or gi >= p['bi'] + hold:
                cash += sell_proceeds(p['shares'], px, etf[si])
            else:
                remain.append(p)
        positions = remain

        slots = TOPK - len(positions)
        can_buy = (min_breadth is None or breadth[gi] >= min_breadth)
        if slots > 0 and can_buy and gi < D - 1 and cash >= 10000:
            idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi, idx])[:slots]]:
                    if cash < 10000:
                        break
                    si_ = int(si_)
                    entry = close[gi, si_] * (1 + SLIP)
                    cost = 10000 + max(10000 * COMM, COMM_MIN)
                    cash -= cost
                    positions.append(dict(bi=gi, si=si_, shares=10000/entry, cost=cost,
                                          entry=entry, last=entry, partial_done=False))
        mv = cash + sum(p['shares'] * close[gi, p['si']] for p in positions
                        if not np.isnan(close[gi, p['si']]))
        equity.append(mv)

    eq = np.array(equity)
    ds = dates[start_idx(dates):end + 1]
    rets = np.diff(eq) / eq[:-1]
    sharpe = rets.mean() / (rets.std() + 1e-9) * np.sqrt(252) if rets.std() > 0 else 0
    mdd = (eq / np.maximum.accumulate(eq) - 1).min()

    def seg_ret(y):
        m = np.array([d[:4] == y for d in ds])
        return (eq[m][-1] / eq[m][0] - 1) * 100 if m.sum() > 1 else 0

    y26 = seg_ret('2026')
    full = (eq[-1] / INIT - 1) * 100
    print(f'  {label:<40} 全期{full:>+7.1f}% 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% '
          f'| 2026 {y26:>+7.1f}%')
    return dict(label=label, full=full, sharpe=sharpe, mdd=mdd, y26=y26)


def start_idx(dates):
    return next(i for i, d in enumerate(dates) if d[:4] == '2022')


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mask = prim['MACD金叉'] & prim['回踩MA20']
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)

    print('\n===== 针对2026的优化实验（全期 vs 2026）=====')
    print('基线（v1定稿）:')
    run(mask, rank, dates, close, high, low, etf, syms, '涨15%卖半+持20日[基线]', ma20=ma20)

    print('\nA. 降低分批止盈阈值（弱势里够得着）:')
    for tp in [.08, .10, .12]:
        run(mask, rank, dates, close, high, low, etf, syms,
            f'涨{int(tp*100)}%卖半+持20日', partial_tp=tp, ma20=ma20)

    print('\nB. 延长持有到25日（等alpha兑现）:')
    for tp in [.10, .15]:
        run(mask, rank, dates, close, high, low, etf, syms,
            f'涨{int(tp*100)}%卖半+持25日', partial_tp=tp, hold=25, ma20=ma20)

    print('\nC. 市场宽度过滤（弱势不开仓）:')
    for b in [.35, .40, .45]:
        run(mask, rank, dates, close, high, low, etf, syms,
            f'涨15%卖半+宽度≥{int(b*100)}%', partial_tp=.15, min_breadth=b, ma20=ma20)

    print('\nD. 宽度过滤 + 降低止盈 + 延长持有（组合）:')
    for b, tp, h in [(.40, .10, 25), (.40, .12, 25), (.45, .10, 25)]:
        run(mask, rank, dates, close, high, low, etf, syms,
            f'宽度≥{int(b*100)}%+涨{int(tp*100)}%卖半+持{h}日',
            partial_tp=tp, hold=h, min_breadth=b, ma20=ma20)


if __name__ == '__main__':
    main()
