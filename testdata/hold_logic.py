"""回答"为什么20日"：事件研究alpha衰减曲线 + 信号驱动出场(跌破MA/MACD死叉) 对比固定天数。"""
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
MAXH = 60


def event_study(mask, close, dates, start):
    """信号首次出现后第1~60日的平均超额收益(alpha)曲线。"""
    D, N = close.shape
    end = max(i for i, d in enumerate(dates) if d[:4] == YEARS[-1])
    mkt = market_beta(close)
    mkt_cum = np.cumprod(1 + mkt)
    ev = np.argwhere(mask[start:end - MAXH] & ~np.isnan(close[start:end - MAXH]))
    ev[:, 0] += start
    ac = np.full((len(ev), MAXH + 1), np.nan)
    rc = np.full((len(ev), MAXH + 1), np.nan)
    for k, (gi, si) in enumerate(ev):
        p = close[gi, si]
        if np.isnan(p) or p <= 0:
            continue
        for h in range(1, MAXH + 1):
            g = gi + h
            if g < D and not np.isnan(close[g, si]):
                rc[k, h] = close[g, si] / p - 1
                ac[k, h] = rc[k, h] - (mkt_cum[g] / mkt_cum[gi] - 1)
    print(f'\n事件研究：{len(ev)}个信号，信号后第N日相对全市场平均超额收益(alpha)')
    print('-' * 96)
    for h in [1, 3, 5, 10, 15, 20, 25, 30, 40, 50, 60]:
        a = np.nanmean(ac[:, h]) * 100
        r = np.nanmean(rc[:, h]) * 100
        print(f'  第{h:>2}日: 绝对收益{r:>+6.2f}%   alpha {a:>+6.2f}%')
    # 分段_alpha：每个5日区间的边际alpha
    print('  区间边际alpha(每5日):', end=' ')
    for lo in range(0, 60, 5):
        hi = lo + 5
        seg = np.nanmean(ac[:, lo + 1:hi + 1] - np.concatenate(
            [np.zeros((len(ev), 1)), ac[:, lo:hi]], axis=1)) if False else None
    # 简单：用累计alpha差表示每区间新增
    cum = np.nanmean(ac, axis=0)
    for lo in [0, 5, 10, 15, 20, 25, 30, 40, 50]:
        print(f'{lo}-{lo+5}:{(cum[lo+5]-cum[lo])*100:+.2f}%', end='  ')
    print()


def run(mask, rank, dates, close, high, low, etf, syms, ma10, ma20, dif, dea,
        label, trend=None, minhold=3, maxhold=20, partial_tp=None, partial_frac=0.5):
    D, N = close.shape
    start = next(i for i, d in enumerate(dates) if d[:4] == YEARS[0])
    end = max(i for i, d in enumerate(dates) if d[:4] == YEARS[-1])
    pdif = np.r_[np.full((1, N), np.nan, np.float32), dif[:-1]]
    pdea = np.r_[np.full((1, N), np.nan, np.float32), dea[:-1]]
    cash = float(INIT)
    positions = []
    equity, trades = [], []
    reasons = {}

    def settle(p, gi, px, reason, frac=1.0):
        nonlocal cash
        sh = p['shares'] * frac
        cp = p['cost'] * frac
        gross = sh * px * (1 - SLIP)
        fee = max(gross * COMM, COMM_MIN)
        stamp = 0.0 if etf[p['si']] else gross * STAMP
        proceeds = gross - fee - stamp
        cash += proceeds
        pl = proceeds - cp
        trades.append((dates[gi], p['sym'], pl, pl / cp * 100, reason))
        reasons[reason] = reasons.get(reason, 0) + 1
        p['shares'] -= sh
        p['cost'] -= cp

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
            px = close[gi, si]
            # 分批止盈
            if (partial_tp is not None and not p['partial_done']
                    and not np.isnan(high[gi, si])
                    and high[gi, si] >= p['entry'] * (1 + partial_tp)):
                settle(p, gi, p['entry'] * (1 + partial_tp), 'partial', partial_frac)
                p['partial_done'] = True

            reason = None
            ex_px = px
            held = gi - p['bi']
            if trend == 'ma10' and held >= minhold and not np.isnan(ma10[gi, si]) and px < ma10[gi, si]:
                reason = '破MA10'
            elif trend == 'ma20' and held >= minhold and not np.isnan(ma20[gi, si]) and px < ma20[gi, si]:
                reason = '破MA20'
            elif trend == 'dead' and held >= minhold and not np.isnan(dif[gi, si]) and not np.isnan(pdif[gi, si]) \
                    and pdif[gi, si] >= pdea[gi, si] and dif[gi, si] < dea[gi, si]:
                reason = 'MACD死叉'
            elif trend == 'ma10_or_dead' and held >= minhold:
                b1 = not np.isnan(ma10[gi, si]) and px < ma10[gi, si]
                b2 = not np.isnan(pdif[gi, si]) and pdif[gi, si] >= pdea[gi, si] and dif[gi, si] < dea[gi, si]
                if b1 or b2:
                    reason = '破MA10/死叉'
            if reason is None and gi >= p['bi'] + maxhold:
                reason, ex_px = 'time', px
            if reason:
                settle(p, gi, ex_px, reason)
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
                                          entry=entry, last=entry, partial_done=False))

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
    win = np.mean([t[2] > 0 for t in trades]) * 100 if trades else 0
    ann = ((final / INIT) ** (252 / len(eq)) - 1) * 100
    yr = []
    for y in YEARS:
        ym = np.array([d[:4] == y for d in ds])
        if ym.sum() > 1:
            yr.append(f'{y} {(eq[ym][-1]/eq[ym][0]-1)*100:+.1f}%')
    print(f'  {label:<34} 终值{final:>9,.0f} 收益{final/INIT-1:>+7.1%} 年化{ann:>+6.1f}% '
          f'夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% {len(trades):>4}笔 胜率{win:>5.1f}%')
    print(f'      出场{reasons} 年度: {" ".join(yr)}')
    return dict(label=label, final=final, ann=ann, sharpe=sharpe, mdd=mdd,
                trades=len(trades), win=win, eq=eq, trades_list=trades)


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mask = prim['MACD金叉'] & prim['回踩MA20']
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    start = next(i for i, d in enumerate(dates) if d[:4] == YEARS[0])

    event_study(mask, close, dates, start)

    print('\n===== 信号驱动出场 vs 固定天数（均含"涨15%卖半"分批） =====')
    cfgs = [
        dict(label='固定20日(基准)', maxhold=20, partial_tp=.15, partial_frac=.5),
        dict(label='固定30日', maxhold=30, partial_tp=.15, partial_frac=.5),
        dict(label='固定60日', maxhold=60, partial_tp=.15, partial_frac=.5),
        dict(label='破MA10出场(最长60日兜底)', trend='ma10', maxhold=60, minhold=3, partial_tp=.15, partial_frac=.5),
        dict(label='破MA20出场(最长60日兜底)', trend='ma20', maxhold=60, minhold=3, partial_tp=.15, partial_frac=.5),
        dict(label='MACD死叉出场(最长60日兜底)', trend='dead', maxhold=60, minhold=3, partial_tp=.15, partial_frac=.5),
        dict(label='破MA10或死叉(最长60日兜底)', trend='ma10_or_dead', maxhold=60, minhold=3, partial_tp=.15, partial_frac=.5),
    ]
    for cfg in cfgs:
        run(mask, rank, dates, close, high, low, etf, syms, ma10, ma20, dif, dea, cfg['label'],
            **{k: v for k, v in cfg.items() if k != 'label'})


if __name__ == '__main__':
    main()
