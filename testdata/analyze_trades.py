"""按买入年份分类279笔交易 + 统计账户同时持仓市值峰值。"""
import sys
from collections import defaultdict
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives,
                            SLIP, COMM, COMM_MIN, STAMP)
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


def run(dates, close, high, etf, syms, mask, rank):
    D, N = close.shape
    cash = float(INIT)
    positions = []
    trades = []
    exposure_log = []  # (date, 持仓市值, 持仓只数)
    for gi in range(60, D):
        remain = []
        for p in positions:
            si = p['si']
            if np.isnan(close[gi, si]):
                if gi >= p['bi'] + HOLD:
                    px = p['last']
                    proceeds = sell_proceeds(p['shares'], px, etf[si])
                    cash += proceeds
                    pl = (p['partial'][2] if p['partial'] else 0) + (proceeds - p['cost'])
                    trades.append((dates[p['bi']], p['sym'], pl, bool(p['partial'])))
                else:
                    remain.append(p)
                continue
            px = close[gi, si]
            p['last'] = px
            if (not p['partial_done'] and not np.isnan(high[gi, si])
                    and high[gi, si] >= p['entry'] * (1 + PARTIAL_TP)):
                sp = p['entry'] * (1 + PARTIAL_TP)
                sh = p['shares'] * PARTIAL_FRAC
                cp = p['cost'] * PARTIAL_FRAC
                cash += sell_proceeds(sh, sp, etf[si])
                p['partial'] = (dates[gi], sp, sell_proceeds(sh, sp, etf[si]) - cp)
                p['shares'] -= sh
                p['cost'] -= cp
                p['partial_done'] = True
            if gi >= p['bi'] + HOLD:
                proceeds = sell_proceeds(p['shares'], px, etf[si])
                cash += proceeds
                pl = (p['partial'][2] if p['partial'] else 0) + (proceeds - p['cost'])
                trades.append((dates[p['bi']], p['sym'], pl, bool(p['partial'])))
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
                    positions.append(dict(bi=gi, si=si_, sym=syms[si_], entry=entry,
                                          shares=10000 / entry, cost=cost, last=entry,
                                          partial=None, partial_done=False))
        exposure = sum(p['shares'] * close[gi, p['si']] for p in positions
                       if not np.isnan(close[gi, p['si']]))
        exposure_log.append((dates[gi], exposure, len(positions)))
    return trades, exposure_log


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    mask = prim['MACD金叉'] & prim['回踩MA20']
    rank = rank_factor('R5_综合', close, ma5, ma10, ma20, dif, dea)
    trades, log = run(dates, close, high, etf, syms, mask, rank)

    # ===== 按买入年份分类 =====
    by = defaultdict(list)
    for bd, sym, pl, part in trades:
        by[bd[:4]].append((pl, part))
    print(f'\n===== 279笔按买入年份分类（共{len(trades)}笔）=====')
    print(f"{'年份':<6}{'笔数':>5}{'盈利':>5}{'亏损':>5}{'胜率':>7}{'总盈亏':>10}{'均盈亏':>8}{'分批笔':>7}")
    print('-' * 56)
    for y in sorted(by):
        v = by[y]
        pls = [x[0] for x in v]
        win = sum(1 for p in pls if p > 0)
        part = sum(1 for x in v if x[1])
        print(f'{y:<6}{len(v):>5}{win:>5}{len(v)-win:>5}{win/len(v)*100:>6.1f}%'
              f'{sum(pls):>+10.0f}{sum(pls)/len(pls):>+8.0f}{part:>7}')
    tot = [x for v in by.values() for x in v]
    print('-' * 56)
    print(f"{'合计':<6}{len(tot):>5}{sum(1 for x in tot if x[0]>0):>5}"
          f"{sum(1 for x in tot if x[0]<=0):>5}{sum(1 for x in tot if x[0]>0)/len(tot)*100:>6.1f}%"
          f"{sum(x[0] for x in tot):>+10.0f}{sum(x[0] for x in tot)/len(tot):>+8.0f}"
          f"{sum(1 for x in tot if x[1]):>7}")

    # ===== 最大持仓 =====
    mx = max(log, key=lambda x: x[1])
    print(f'\n===== 账户同时持仓市值 =====')
    print(f'峰值 {mx[1]:,.0f} 元  日期 {mx[0]}  当时持仓 {mx[2]} 只')
    byyear_exp = defaultdict(list)
    for d, e, n in log:
        byyear_exp[d[:4]].append((e, d, n))
    print(f"{'年份':<6}{'年内最大持仓':>14}{'日期':>13}{'只数':>6}")
    print('-' * 44)
    for y in sorted(byyear_exp):
        e, d, n = max(byyear_exp[y], key=lambda x: x[0])
        print(f'{y:<6}{e:>14,.0f}{d:>13}{n:>6}')
    print(f'\n持仓只数分布: '
          + ' '.join(f'{n}只:{sum(1 for x in log if x[2]==n)}日'
                     for n in sorted(set(x[2] for x in log))))


if __name__ == '__main__':
    main()
