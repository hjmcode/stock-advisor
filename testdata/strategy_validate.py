"""严格验证挖掘出的Top策略：逐月分解 + 盈亏比 + 严格样本外。
修正数据窥探：只用样本内(7-10月)选策略，样本外(11-12月)纯验证不参与筛选。
"""
import sys
from collections import defaultdict
import numpy as np

sys.path.insert(0, str(Path(__file__).parent) if False else 'testdata')
sys.stdout.reconfigure(encoding='utf-8')
from strategy_miner import (load_stocks, sig_rsi30, sig_deep_dd, simulate,
                            IN_START, OUT_START)

stocks = load_stocks()
TOP = [
    ('RSI30反弹 + 持有20日', sig_rsi30, 'H20', 0),
    ('深跌20%反弹 + 持有20日(>100亿)', sig_deep_dd, 'H20', 100),
    ('深跌20%反弹 + 持有20日(全市场)', sig_deep_dd, 'H20', 0),
    ('RSI30反弹 + 止盈15%/止损10%', sig_rsi30, 'TP15SL10', 0),
]

for name, sig, rule, cap_min in TOP:
    by_month = defaultdict(list)
    for s in stocks:
        if cap_min > 0 and s.cap < cap_min:
            continue
        for i in np.where(sig(s))[0]:
            if i <= 60 or i + 1 >= len(s.cl):
                continue
            ret = simulate(s, [i], rule)
            if ret:
                by_month[s.dates[i][:7]].append(ret[0])
    print('=' * 92)
    print(f'{name}  |  出场={rule}  市值门槛={cap_min}亿')
    print(f"{'月份':<9}{'笔数':>6}{'胜率':>8}{'均收益':>9}{'中位':>8}{'盈亏比':>8}{'总收益':>10}")
    for m in sorted(by_month):
        a = np.array(by_month[m])
        w, l = a[a > 0], a[a <= 0]
        pl = w.mean() / abs(l.mean()) if len(w) and len(l) and l.mean() != 0 else 0
        print(f'{m:<9}{len(a):>6}{len(w)/len(a)*100:>7.1f}%{a.mean():>8.2f}%'
              f'{np.median(a):>7.2f}%{pl:>8.2f}{a.sum():>10.0f}')
    allret = np.array([x for v in by_month.values() for x in v])
    print(f"{'合计':<9}{len(allret):>6}{len(allret[allret>0])/len(allret)*100:>7.1f}%"
          f"{allret.mean():>8.2f}%{np.median(allret):>7.2f}%")
