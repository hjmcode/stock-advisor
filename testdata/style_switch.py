"""动态风格切换验证：用过去数据判断当前该用反转还是动量，严格无未来函数。
基于5年alpha挖掘的发现：反转因子隔年正负交替（21+/22-/23+24+25+/26-）。
状态判断只用当前日之前的数据：
  S1 市场动量：全市场等权指数 > MA120 → 用动量(买涨最多)；否则反转
  S2 市场短期趋势：指数过去20日收益 > 0 → 动量；否则反转
  S3 波动率：过去60日市场波动率 > 历史中位数 → 反转；否则动量
  S4 因子动量：过去120天反转因子累计alpha > 0 → 反转；否则动量
  S5 集成：S1+S2+S3 投票
每个交易日按状态选方向，全市场横截面买top5%，持5/10日，计算alpha。
验证标准：5年每年alpha都为正 + 每年交易数足够。
"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
from alpha_miner import load, build_market, build_factors, trade_alpha, build_rank


def sma(a, p):
    out = np.full(len(a), np.nan)
    c = np.cumsum(a)
    out[p-1:] = (c[p-1:] - np.concatenate(([0.0], c[:-p]))) / p
    return out


def build_states(dates, daily):
    """为每个交易日计算各状态指标（严格只用历史数据）"""
    n = len(dates)
    equity = np.cumprod(1 + daily)
    if len(equity) < n:
        equity = np.r_[equity, equity[-1]]
    ma120 = sma(equity, 120)
    ma60 = sma(equity, 60)

    states = {}
    for i, d in enumerate(dates):
        s = {}
        # S1: 长期动量
        s['S1'] = (equity[i] > ma120[i]) if not np.isnan(ma120[i]) else None
        # S2: 短期趋势
        s['S2'] = (equity[i] > equity[i-20]) if i >= 20 else None
        # S3: 波动率状态
        if i >= 60:
            v = np.std(daily[max(0, i-60):i])
            hist = np.std(daily[max(0, i-250):i]) if i >= 250 else v
            s['S3'] = v > hist  # 高波动→反转
        else:
            s['S3'] = None
        # S5: 集成投票（动量票S1/S2取反, 反转票S3; 2:1多数）
        if all(s[k] is not None for k in ('S1', 'S2', 'S3')):
            momentum_votes = int(s['S1']) + int(s['S2']) + int(not s['S3'])
            s['S5'] = momentum_votes >= 2
        else:
            s['S5'] = None
        states[d] = s
    return states


def backtest_switch(stocks, dates, daily, states, factor, top_pct, hold,
                    state_key, cap_min=0, y0='0000', y1='9999'):
    """按状态动态切换方向回测"""
    rev_sel = build_rank(stocks, factor, top_pct, cap_min, True)    # 反转:买因子最小
    mom_sel = build_rank(stocks, factor, top_pct, cap_min, False)   # 动量:买因子最大

    rets, alphas = [], []
    monthly = {}
    for si, s in enumerate(stocks):
        if cap_min > 0 and s['cap'] < cap_min:
            continue
        n = len(s['cl'])
        for i in range(120, n - hold):  # 从120天后开始(状态指标预热)
            d = s['dates'][i]
            if not (y0 <= d[:4] <= y1):
                continue
            st = states[d].get(state_key) if d in states else None
            if st is None:
                continue
            # st=True 表示动量状态(买涨最多); False=反转状态(买跌最多)
            sel = mom_sel if st else rev_sel
            if si not in sel.get(i, ()):
                continue
            res = trade_alpha(s, i, hold, daily, None)
            if res:
                rets.append(res[0])
                alphas.append(res[1])
                monthly.setdefault(d[:7], []).append(res[1])
    if not alphas:
        return None
    a, b = np.array(rets), np.array(alphas)
    return {
        'n': len(a), 'ret': a.mean(), 'alpha': b.mean(),
        'win': np.sum(b > 0) / len(b) * 100,
        't': b.mean() / (b.std()/np.sqrt(len(b))) if b.std() > 0 else 0,
        'monthly': monthly,
    }


def main():
    stocks = load()
    dates, daily = build_market(stocks)
    build_factors(stocks)
    states = build_states(dates, daily)
    print(f'状态计算完成: {len(dates)} 个交易日\n')

    years = ['2021', '2022', '2023', '2024', '2025', '2026']
    print('=' * 130)
    print('动态风格切换 —— 逐年alpha（每笔超越大盘%）, 目标: 每年都为正')
    print('=' * 130)
    for factor, hold in [('r10', 5), ('r10', 10), ('r20', 5), ('score', 5)]:
        for sk in ['S1', 'S2', 'S3', 'S5']:
            line = f'{factor:<6}持{hold:>2}日 {sk:>2} | '
            allalpha = []
            for y in years:
                r = backtest_switch(stocks, dates, daily, states, factor, 0.05, hold,
                                    sk, y0=y, y1=y)
                if r and r['n'] >= 20:
                    line += f'{y[2:]}:{r["alpha"]:+.2f}/{r["n"]:<5} '
                    allalpha.append(r['alpha'])
                else:
                    line += f'{y[2:]}:   -       '
            if allalpha:
                line += f' | 正年{sum(1 for x in allalpha if x>0)}/{len(allalpha)}'
            print(line)
        print()

    print('=' * 130)
    print('最详细介绍：S5集成 + r10持5日 + 逐年逐月')
    print('=' * 130)
    r = backtest_switch(stocks, dates, daily, states, 'r10', 0.05, 5, 'S5')
    if r:
        for m in sorted(r['monthly']):
            a = np.array(r['monthly'][m])
            print(f'  {m}  {len(a):>5}笔  alpha均值{a.mean():+.2f}%  合计{a.sum():+.0f}')


if __name__ == '__main__':
    main()
