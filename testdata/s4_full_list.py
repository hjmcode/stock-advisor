"""导出S4组合全部275笔交易明细到文件（完整表格，无省略）。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from pattern_search import (load_matrix, calc_indicators, build_primitives, SLIP, COMM, COMM_MIN)
from two_stage import rank_factor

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
                trades.append((dates[bi], syms[si_], close[bi,si_]*(1+SLIP),
                               dates[gi], close[gi,si_]*(1-SLIP), gi-bi,
                               proceeds-cost, (proceeds-cost)/cost*100))
        else:
            rem.append(p)
    positions = rem
    slots = TOPK-len(positions)
    if slots > 0 and cash >= 10000:
        idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
        if len(idx):
            top = idx[np.argsort(-rank[gi, idx])[:slots]]
            for si_ in top:
                if cash < 10000: break
                entry = close[gi,si_]*(1+SLIP)
                shares = 10000/entry
                cost = 10000+max(10000*COMM, COMM_MIN)
                cash -= cost
                positions.append((gi, int(si_), shares, cost))

with open('testdata/s4_all_trades.txt','w',encoding='utf-8') as f:
    f.write('S4最佳组合(MACD金叉+回踩MA20×综合Top5×持20日) 全部交易明细\n')
    f.write('每笔独立按1万元结算(滑点0.1%+佣金万2.5最低5元+印花税0.05%)\n')
    f.write('='*112+'\n')
    f.write(f"{'#':<4}{'买点':<12}{'代码':<9}{'买入价':>9}{'卖出日':<12}{'卖出价':>9}{'天数':>5}{'盈亏(元)':>11}{'收益率':>9}\n")
    f.write('-'*112+'\n')
    for n,t in enumerate(trades,1):
        f.write(f"{n:<4}{t[0]:<12}{t[1]:<9}{t[2]:>9.2f}{t[3]:<12}{t[4]:>9.2f}"
                f"{t[5]:>5}{t[6]:>+11.2f}{t[7]:>+8.2f}%\n")
    p=np.array([t[6] for t in trades])
    f.write('='*112+'\n')
    f.write(f'合计 {len(trades)} 笔  总盈亏 {p.sum():+.2f} 元  胜率 {np.sum(p>0)/len(p)*100:.1f}%\n')
print(f'已导出 {len(trades)} 笔到 testdata/s4_all_trades.txt')
