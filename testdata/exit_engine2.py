"""摘桃子第二轮：最优持有期扫描 + 分批止盈(涨一段卖一半) + 无硬止损目标止盈 + 宽止损。"""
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
        tp=None, sl=None, trail=None, maxhold=20,
        partial_tp=None, partial_frac=0.5, peak_mode='high'):
    D, N = close.shape
    start = next(i for i, d in enumerate(dates) if d[:4] == YEARS[0])
    end = max(i for i, d in enumerate(dates) if d[:4] == YEARS[-1])
    cash = float(INIT)
    positions = []
    equity, trades = [], []
    reasons = {}

    def settle(p, gi, px, reason, frac=1.0):
        nonlocal cash
        sh = p['shares'] * frac
        cost_part = p['cost'] * frac
        gross = sh * px * (1 - SLIP)
        fee = max(gross * COMM, COMM_MIN)
        stamp = 0.0 if etf[p['si']] else gross * STAMP
        proceeds = gross - fee - stamp
        cash += proceeds
        pl = proceeds - cost_part
        trades.append((dates[p['bi']], dates[gi], p['sym'], p['entry'], px,
                       gi - p['bi'], pl, pl / cost_part * 100, reason))
        reasons[reason] = reasons.get(reason, 0) + 1
        p['shares'] -= sh
        p['cost'] -= cost_part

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
            # 分批止盈：涨到目标先卖一部分锁利润，剩余继续持有（只触发一次）
            if (partial_tp is not None and not p['partial_done']
                    and not np.isnan(high[gi, si])
                    and high[gi, si] >= entry * (1 + partial_tp)):
                settle(p, gi, entry * (1 + partial_tp), 'partial', partial_frac)
                p['partial_done'] = True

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
            if p['shares'] > 1e-9:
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
                                          entry=entry, peak=entry, last=entry,
                                          partial_done=False))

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
    wins = [t for t in trades if t[8] != 'stop']
    win = np.mean([t[7] > 0 for t in trades]) * 100 if trades else 0
    hold_avg = np.mean([t[5] for t in trades]) if trades else 0
    ann = ((final / INIT) ** (252 / len(eq)) - 1) * 100
    yr = []
    for y in YEARS:
        ym = np.array([d[:4] == y for d in ds])
        if ym.sum() > 1:
            yr.append(f'{y} {(eq[ym][-1]/eq[ym][0]-1)*100:+.1f}%')
    print(f'  {label:<32} 终值{final:>9,.0f} 收益{final/INIT-1:>+7.1%} 年化{ann:>+6.1f}% '
          f'夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% {len(trades):>4}笔 胜率{win:>5.1f}% 均持{hold_avg:>4.1f}d')
    print(f'      出场{reasons} 年度: {" ".join(yr)}')
    return dict(label=label, final=final, ann=ann, sharpe=sharpe, mdd=mdd,
                trades=len(trades), win=win, hold=hold_avg, eq=eq, trades_list=trades)


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mask = prim['MACD金叉'] & prim['回踩MA20']
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)

    configs = []
    # 1) 纯时间出场：扫描最优持有天数（回答"20日合不合理"）
    for h in [5, 10, 15, 20, 25, 30, 40]:
        configs.append(dict(label=f'纯持有{h}日', maxhold=h))
    # 2) 分批止盈：涨一段卖一半锁利润，剩余持有到期
    for pt in [.08, .12, .15, .20]:
        configs.append(dict(label=f'分批止盈:涨{int(pt*100)}%卖半×持20日',
                            partial_tp=pt, partial_frac=.5, maxhold=20))
    # 3) 不设硬止损，只有目标止盈（减少被洗出）
    for tp in [.10, .15, .20, .25]:
        configs.append(dict(label=f'目标止盈{int(tp*100)}%无止损×持20日', tp=tp, maxhold=20))
    # 4) 宽止损15% + 目标止盈
    for tp in [.15, .20]:
        configs.append(dict(label=f'目标{int(tp*100)}%+宽止损15%', tp=tp, sl=.15, maxhold=25))

    print('\n===== 第二轮：摘桃子变体 =====')
    results = []
    for cfg in configs:
        kw = {k: v for k, v in cfg.items() if k != 'label'}
        results.append(run(mask, rank, dates, close, high, low, etf, syms, cfg['label'], **kw))

    print('\n' + '=' * 118)
    print(f"{'方案':<34}{'终值':>10}{'收益':>9}{'年化':>8}{'夏普':>7}{'回撤':>8}{'笔数':>6}{'胜率':>7}{'均持':>7}")
    print('-' * 118)
    for r in results:
        print(f"{r['label']:<34}{r['final']:>10,.0f}{(r['final']/INIT-1)*100:>8.1f}%"
              f"{r['ann']:>7.1f}%{r['sharpe']:>7.2f}{r['mdd']*100:>7.1f}%"
              f"{r['trades']:>6}{r['win']:>6.1f}%{r['hold']:>6.1f}d")


if __name__ == '__main__':
    main()
