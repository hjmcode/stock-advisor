"""真实净值曲线验证：每天买入TopK，每笔1万，持N日，模拟账户逐日市值。
关键修正：资金是有限的——同时最多持有 K×N 笔，新信号出现时若名额满则不买（真实可执行）。
对比基准：全市场等权买入持有。
成本：滑点0.1%+佣金万2.5最低5元+印花税0.05%(卖出)。
"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives,
                            market_beta, SLIP, COMM, COMM_MIN, STAMP)
from two_stage import rank_factor

INIT = 100000  # 10万本金


def run_equity(mask, rank, dates, close, topk, hold, years, label):
    D, N = close.shape
    start = next(i for i,d in enumerate(dates) if d[:4]==years[0])
    end = max(i for i,d in enumerate(dates) if d[:4]==years[-1])
    cash = float(INIT)
    positions = []  # (buy_i, sell_i, shares, cost, si)
    equity = []
    trades = []

    for gi in range(start, end+1):
        # 1. 卖出到期持仓
        remaining = []
        for p in positions:
            bi, si_, shares, cost, idx = p
            if gi >= bi + hold:
                if gi < D and not np.isnan(close[gi, idx]):
                    gross = shares * close[gi, idx] * (1-SLIP)
                    fee = max(gross*COMM, COMM_MIN)
                    stamp = fee*0.2  # 近似印花税
                    cash += gross - fee - stamp
                    trades.append((dates[bi], dates[gi], idx, (gross-fee-stamp)/cost-1))
            else:
                remaining.append(p)
        positions = remaining

        # 2. 新开仓（名额=topk，每笔1万，现金够才买）
        active = len(positions)
        slots = topk - active
        if slots > 0 and gi < D-hold and cash >= 10000:
            idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
            if len(idx) > 0:
                top = idx[np.argsort(-rank[gi, idx])[:slots]]
                for si_ in top:
                    if cash < 10000: break
                    entry = close[gi, si_]*(1+SLIP)
                    shares = 10000/entry
                    cost = 10000 + max(10000*COMM, COMM_MIN)
                    cash -= cost
                    positions.append((gi, int(si_), shares, cost, int(si_)))

        # 3. 计算当日账户市值
        mv = cash
        for bi, si_, shares, cost, idx in positions:
            if gi < D and not np.isnan(close[gi, idx]):
                mv += shares * close[gi, idx]
        equity.append(mv)

    eq = np.array(equity)
    if len(eq) == 0:
        return None
    rets = np.diff(eq)/eq[:-1]
    sharpe = rets.mean()/(rets.std()+1e-9)*np.sqrt(252) if rets.std()>0 else 0
    mdd = (eq/np.maximum.accumulate(eq)-1).min()

    # 基准：全市场等权买入持有
    dates_slice = dates[start:end+1]
    market = market_beta(close)
    bench = INIT*np.cumprod(1+market[start:end+1])

    print(f'\n{label}')
    print('-'*90)
    print(f'  期间: {dates_slice[0]} ~ {dates_slice[-1]} ({len(eq)}个交易日)')
    print(f'  策略: 10万 → {eq[-1]:,.0f}元  收益 {(eq[-1]/INIT-1)*100:+.1f}%  '
          f'年化 {((eq[-1]/INIT)**(252/len(eq))-1)*100:+.1f}%')
    print(f'  基准: 10万 → {bench[-1]:,.0f}元  收益 {(bench[-1]/INIT-1)*100:+.1f}%')
    print(f'  超额: {((eq[-1]/INIT)-(bench[-1]/INIT))*100:+.1f}%  '
          f'夏普{sharpe:.2f} 最大回撤{mdd*100:.1f}%')
    print(f'  交易 {len(trades)} 笔, 胜率'
          f'{np.mean([t[3]>0 for t in trades])*100:.1f}%' if trades else '  无交易')
    # 年度收益
    for y in years:
        ym = np.array([d[:4]==y for d in dates_slice])
        if ym.sum()>1:
            ye = eq[ym]
            print(f'    {y}: {(ye[-1]/ye[0]-1)*100:+.1f}%')
    return eq, bench


def main():
    print('加载数据...')
    dates, close, high, low, etf, syms = load_matrix()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    prim = build_primitives(close, ma5, ma10, ma20, dif, dea)
    years = ['2022','2023','2024','2025','2026']

    configs = [
        ('S4金叉回踩MA20×综合Top5×20日',
         prim['MACD金叉']&prim['回踩MA20'],
         rank_factor('R5_综合',close,ma5,ma10,ma20,dif,dea),5,20),
        ('S4金叉回踩MA20×收敛Top5×20日',
         prim['MACD金叉']&prim['回踩MA20'],
         rank_factor('R2_均线收敛',close,ma5,ma10,ma20,dif,dea),5,20),
        ('S1价<MA5金叉×MACD柱Top5×20日',
         prim['价<MA5']&prim['MACD金叉'],
         rank_factor('R1_MACD柱',close,ma5,ma10,ma20,dif,dea),5,20),
        ('S3空头排列DIF>DEA×超跌Top3×20日',
         prim['空头排列5<10<20']&prim['DIF>DEA'],
         rank_factor('R3_超跌乖离',close,ma5,ma10,ma20,dif,dea),3,20),
    ]
    for name, mask, rank, topk, hold in configs:
        run_equity(mask, rank, dates, close, topk, hold, years, name)


if __name__=='__main__': main()
