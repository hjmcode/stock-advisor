"""第二套模型：底部放量搜索（价格仍在低位 + 成交量明显上升）。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, build_primitives, market_beta

H = 20
YEARS = [2022, 2023, 2024, 2025, 2026]


def main():
    print('加载数据...')
    dates, close, high, low, vol, etf, syms = load_matrix_with_vol()
    ma5, ma10, ma20, dif, dea = calc_indicators(close)
    P = build_primitives(close, ma5, ma10, ma20, dif, dea)
    D, N = close.shape
    mkt_cum = np.cumprod(1 + market_beta(close))

    fut = np.full_like(close, np.nan)
    fut[:D-H] = close[H:] / close[:D-H] - 1
    mkt_fut = np.full(D, np.nan)
    mkt_fut[:D-H] = mkt_cum[H:] / mkt_cum[:D-H] - 1
    alpha = fut - mkt_fut[:, None]
    yr = np.array([int(d[:4]) for d in dates])

    def vma(n):
        out = np.full_like(vol, np.nan)
        for i in range(n, D):
            out[i] = np.nanmean(vol[i-n:i], axis=0)
        return out
    v5, v10, v20 = vma(5), vma(10), vma(20)
    vr5, vr10, vr20 = vol/v5, vol/v10, vol/v20

    # 成交量创N日新高（当日量 > 过去N日最高量）
    def vnew(n):
        out = np.full_like(vol, np.nan)
        for i in range(n, D):
            out[i] = np.nanmax(vol[i-n:i], axis=0)
        return vol / out

    vsurge5, vsurge10 = vnew(5), vnew(10)

    bias20 = close/ma20 - 1
    # 接近N日新低：当前价距过去N日最低价的幅度
    def near_low(n):
        out = np.full_like(close, np.nan)
        for i in range(n, D):
            out[i] = np.nanmin(low[i-n:i], axis=0)
        return close / out - 1
    nl20, nl60 = near_low(20), near_low(60)

    pdif = np.r_[np.full((1,N),np.nan,np.float32), dif[:-1]]
    pdea = np.r_[np.full((1,N),np.nan,np.float32), dea[:-1]]

    # 底部条件（价格位置）
    bottoms = {
        '超跌<-5%': bias20 < -0.05,
        '超跌<-8%': bias20 < -0.08,
        '近20日低点+3%内': nl20 < 0.03,
        '近60日低点+5%内': nl60 < 0.05,
        '空头排列': P['空头排列5<10<20'],
        '空头&超跌<-3%': P['空头排列5<10<20'] & (bias20 < -0.03),
    }
    # 放量条件（成交量明显上升）
    surges = {
        '量比vr5>1.5': vr5 > 1.5,
        '量比vr5>2': vr5 > 2,
        '量比vr5>3': vr5 > 3,
        '量比vr20>2': vr20 > 2,
        '量比vr20>3': vr20 > 3,
        '量创5日新高>1.2': vsurge5 > 1.2,
        '量创10日新高>1.2': vsurge10 > 1.2,
    }
    # 动能过滤（可选）
    moms = {
        '无动能过滤': np.ones_like(alpha, bool),
        'DIF>DEA': dif > dea,
        'DIF上行': dif > pdif,
        'MACD柱放大': (dif-dea) > (pdif-pdea),
    }

    def evaluate(mask):
        m = mask & ~np.isnan(alpha)
        if m.sum() < 150:
            return None
        per = []
        for y in YEARS:
            sel = m & (yr[:, None] == y)
            if sel.sum() < 15:
                return None
            a = alpha[sel].mean()
            if np.isnan(a):
                return None
            per.append((a, sel.sum()))
        return per

    rows = []
    for bn, bm in bottoms.items():
        for sn, sm in surges.items():
            for mn, mm in moms.items():
                per = evaluate(bm & sm & mm)
                if per:
                    rows.append((per[-1][0], per[-1][1], np.mean([x[0] for x in per[:4]]),
                                 sum(1 for x in per[:4] if x[0] > 0), f'{bn}+{sn}+{mn}'))

    print(f'\n===== 底部放量规律（按历史均alpha排序，要求历史≥3/4年正）=====')
    good = [r for r in rows if r[3] >= 3 and r[2] > 0]
    good.sort(key=lambda x: x[2], reverse=True)
    print(f"{'26alpha':>9}{'26样本':>7}{'历史均':>9}{'正年':>5}  信号")
    print('-' * 92)
    for a26, n26, ah, ph, name in good[:40]:
        print(f'{a26*100:>+8.2f}%{n26:>7}{ah*100:>+8.2f}%{ph:>3}/4  {name}')

    print(f'\n===== 2026 alpha最高（底部放量）=====')
    rows.sort(reverse=True)
    for a26, n26, ah, ph, name in rows[:20]:
        print(f'{a26*100:>+8.2f}%{n26:>7}{ah*100:>+8.2f}%{ph:>3}/4  {name}')


if __name__ == '__main__':
    main()
