"""摘桃子式动态出场回测：目标止盈/移动止盈/止损/时间止损 vs 固定持有20日。
入场沿用S4(MACD金叉+回踩MA20)×综合Top5，每笔1万，最多5持仓，只改出场规则。
成本统一: 滑点0.1% + 佣金万2.5(最低5元) + 印花税0.05%(卖出,ETF免)。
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
YEARS = ['2022', '2023', '2024', '2025', '2026']


def run(mask, rank, dates, close, high, low, etf, syms, label,
        tp=None, sl=None, trail=None, maxhold=20, peak_mode='high'):
    D, N = close.shape
    start = next(i for i, d in enumerate(dates) if d[:4] == YEARS[0])
    end = max(i for i, d in enumerate(dates) if d[:4] == YEARS[-1])
    cash = float(INIT)
    positions = []
    equity, trades = [], []
    reasons = {}

    def settle(p, gi, px, reason):
        nonlocal cash
        gross = p['shares'] * px * (1 - SLIP)
        fee = max(gross * COMM, COMM_MIN)
        stamp = 0.0 if etf[p['si']] else gross * STAMP
        proceeds = gross - fee - stamp
        cash += proceeds
        pl = proceeds - p['cost']
        trades.append((dates[p['bi']], dates[gi], p['sym'], p['entry'], px,
                       gi - p['bi'], pl, pl / p['cost'] * 100, reason))
        reasons[reason] = reasons.get(reason, 0) + 1

    for gi in range(start, end + 1):
        remain = []
        for p in positions:
            si = p['si']
            if np.isnan(close[gi, si]):
                if gi >= p['bi'] + maxhold:
                    settle(p, gi, p['last'], 'time_halt')
                else:
                    remain.append(p)
                continue

            ph = high[gi, si] if peak_mode == 'high' else close[gi, si]
            if not np.isnan(ph) and ph > p['peak']:
                p['peak'] = ph
            p['last'] = close[gi, si]

            entry = p['entry']
            reason, px = None, None
            if sl is not None and not np.isnan(low[gi, si]) and low[gi, si] <= entry * (1 - sl):
                reason, px = 'stop', entry * (1 - sl)
            elif tp is not None and not np.isnan(high[gi, si]) and high[gi, si] >= entry * (1 + tp):
                reason, px = 'target', entry * (1 + tp)
            elif (trail is not None and p['peak'] > entry
                  and close[gi, si] <= p['peak'] * (1 - trail)):
                reason, px = 'trail', close[gi, si]
            elif gi >= p['bi'] + maxhold:
                reason, px = 'time', close[gi, si]

            if reason:
                settle(p, gi, px, reason)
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
                                          shares=10000 / entry, cost=cost,
                                          entry=entry, peak=entry, last=entry))

        mv = cash
        for p in positions:
            px = close[gi, p['si']]
            if not np.isnan(px):
                mv += p['shares'] * px
        equity.append(mv)

    eq = np.array(equity)
    rets = np.diff(eq) / eq[:-1]
    sharpe = rets.mean() / (rets.std() + 1e-9) * np.sqrt(252) if rets.std() > 0 else 0
    mdd = (eq / np.maximum.accumulate(eq) - 1).min()
    mkt = market_beta(close)
    bench = INIT * np.cumprod(1 + mkt[start:end + 1])
    ds = dates[start:end + 1]
    final = eq[-1]
    win = np.mean([t[7] > 0 for t in trades]) * 100 if trades else 0
    hold_avg = np.mean([t[5] for t in trades]) if trades else 0
    pl_avg = np.mean([t[6] for t in trades]) if trades else 0

    print(f'\n【{label}】')
    print(f'  10万→{final:,.0f}元 ({final/INIT-1:+.1f}%) 年化{((final/INIT)**(252/len(eq))-1)*100:+.1f}% '
          f'基准{bench[-1]/INIT-1:+.1f}% 超额{(final-bench[-1])/INIT*100:+.1f}%')
    print(f'  夏普{sharpe:.2f} 最大回撤{mdd*100:.1f}% | {len(trades)}笔 胜率{win:.1f}% '
          f'均持{hold_avg:.1f}日 均盈亏{pl_avg:+,.0f}元')
    print(f'  出场: {reasons}')
    yr = []
    for y in YEARS:
        ym = np.array([d[:4] == y for d in ds])
        if ym.sum() > 1:
            yr.append(f'{y} {(eq[ym][-1]/eq[ym][0]-1)*100:+.1f}%')
    print(f'  年度: {" ".join(yr)}')
    return dict(label=label, final=final, ret=final/INIT-1, sharpe=sharpe,
                mdd=mdd, trades=len(trades), win=win, hold=hold_avg,
                eq=eq, bench=bench, trades_list=trades)


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mask = prim['MACD金叉'] & prim['回踩MA20']
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)

    configs = [
        dict(label='固定20日(原方案)', maxhold=20),
        dict(label='目标止盈8%+止损8%', tp=.08, sl=.08, maxhold=20),
        dict(label='目标止盈12%+止损8%', tp=.12, sl=.08, maxhold=20),
        dict(label='目标止盈15%+止损8%', tp=.15, sl=.08, maxhold=20),
        dict(label='移动止盈8%+止损8%', trail=.08, sl=.08, maxhold=20),
        dict(label='移动止盈12%+止损8%', trail=.12, sl=.08, maxhold=20),
        dict(label='摘桃子:目标20%+移动8%+止损8%', tp=.20, trail=.08, sl=.08, maxhold=30),
        dict(label='摘桃子:目标15%+移动10%+止损8%', tp=.15, trail=.10, sl=.08, maxhold=30),
    ]
    results = []
    for cfg in configs:
        kw = {k: v for k, v in cfg.items() if k != 'label'}
        results.append(run(mask, rank, dates, close, high, low, etf, syms,
                           cfg['label'], **kw))

    print('\n' + '=' * 104)
    print(f"{'方案':<34}{'终值':>11}{'收益':>9}{'年化':>8}{'夏普':>7}{'回撤':>8}{'笔数':>6}{'胜率':>7}{'均持':>7}")
    print('-' * 104)
    for r in results:
        print(f"{r['label']:<34}{r['final']:>11,.0f}{r['ret']*100:>8.1f}%"
              f"{((r['final']/INIT)**(252/len(r['eq']))-1)*100:>7.1f}%"
              f"{r['sharpe']:>7.2f}{r['mdd']*100:>7.1f}%{r['trades']:>6}{r['win']:>6.1f}%{r['hold']:>6.1f}d")


if __name__ == '__main__':
    main()
