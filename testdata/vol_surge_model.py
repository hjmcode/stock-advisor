"""底部放量第二套模型真实净值验证：超跌+放量+DIF>DEA。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, SLIP, COMM, COMM_MIN, STAMP
from two_stage import rank_factor

CAP = 100000
TOPK = 5
YEARS = ['2022', '2023', '2024', '2025', '2026']


def run(mask, rank, dates, close, high, etf, syms, label, hold=20, partial=True):
    D, N = close.shape
    start = next(i for i, d in enumerate(dates) if d[:4] == '2022')
    cash = float(CAP)
    pos, eq, ntr = [], [], 0
    for gi in range(start, D):
        rem = []
        for pp in pos:
            si = pp['si']
            if np.isnan(close[gi, si]):
                if gi >= pp['bi']+hold:
                    cash += sell(pp['shares'], pp['last'], si, etf); ntr += 1
                else:
                    rem.append(pp)
                continue
            px = close[gi, si]
            if partial and not pp['pd'] and not np.isnan(high[gi, si]) and high[gi, si] >= pp['entry']*1.15:
                sh = pp['shares']*.5
                cash += sell(sh, pp['entry']*1.15, si, etf)
                pp['shares'] -= sh; pp['pd'] = True
            if gi >= pp['bi']+hold:
                cash += sell(pp['shares'], px, si, etf); ntr += 1
            else:
                rem.append(pp)
        pos = rem
        slots = TOPK-len(pos)
        if slots>0 and gi<D-1 and cash>=10000:
            idx = np.where(mask[gi] & ~np.isnan(rank[gi]) & ~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi,idx])[:slots]]:
                    if cash<10000: break
                    si_=int(si_)
                    entry=close[gi,si_]*(1+SLIP)
                    cost=10000+max(10000*COMM,COMM_MIN)
                    cash-=cost
                    pos.append(dict(bi=gi,si=si_,shares=10000/entry,cost=cost,
                                    entry=entry,last=entry,pd=False))
        eq.append(cash + sum(pp['shares']*close[gi,pp['si']] for pp in pos
                             if not np.isnan(close[gi,pp['si']])))
    eq=np.array(eq)
    ds=dates[start:]
    rets=np.diff(eq)/eq[:-1]
    sharpe=rets.mean()/(rets.std()+1e-9)*np.sqrt(252)
    mdd=(eq/np.maximum.accumulate(eq)-1).min()
    yr=[]
    for y in YEARS:
        m=np.array([d[:4]==y for d in ds])
        yr.append((eq[m][-1]/eq[m][0]-1)*100 if m.sum()>1 else 0)
    print(f'  {label:<44} 全期{eq[-1]/CAP-1:>+7.1%} 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% '
          f'{ntr:>4}笔 | '+' '.join(f'{y[2:]}{v:+.0f}%' for y,v in zip(YEARS,yr)))


def sell(sh,px,si,etf):
    gross=sh*px*(1-SLIP)
    fee=max(gross*COMM,COMM_MIN)
    return gross-fee-(0.0 if etf[si] else gross*STAMP)


def main():
    print('加载数据...')
    dates,close,high,low,vol,etf,syms=load_matrix_with_vol()
    ma5,ma10,ma20,dif,dea=calc_indicators(close)
    base=rank_factor('R5_综合',close,ma5,ma10,ma20,dif,dea)
    D,N=close.shape
    z=lambda x:(x-np.nanmean(x))/(np.nanstd(x)+1e-9)

    def vma(n):
        out=np.full_like(vol,np.nan)
        for i in range(n,D):
            out[i]=np.nanmean(vol[i-n:i],axis=0)
        return out
    def vnew(n):
        out=np.full_like(vol,np.nan)
        for i in range(n,D):
            out[i]=np.nanmax(vol[i-n:i],axis=0)
        return vol/out
    v5,v20=vma(5),vma(20)
    vr5,vr20=vol/v5,vol/v20
    vsurge10=vnew(10)
    bias20=close/ma20-1

    rank_oversold=-bias20
    rank_surge=z(-bias20)+z(vr5)+z(dif-dea)

    # 底部放量候选
    m_a=(bias20<-0.08)&(vr20>2)&(dif>dea)
    m_b=(bias20<-0.08)&(vr5>2)&(dif>dea)
    m_c=(bias20<-0.08)&(vsurge10>1.2)&(dif>dea)
    m_d=(bias20<-0.08)&(vr5>1.5)&(dif>dea)

    print('\n===== 底部放量模型真实净值（Top5+涨15%卖半+20日）=====')
    print('  全期 夏普 回撤 笔数 | 逐年22 23 24 25 26')

    print('\n[超跌<-8%+量比vr20>2+DIF>DEA] 历史alpha最高:')
    for rn,rk in [('超跌幅度',rank_oversold),('放量+超跌+动能',rank_surge),('R5综合',base)]:
        run(m_a,rk,dates,close,high,etf,syms,f'vr20>2 × {rn}')

    print('\n[超跌<-8%+量比vr5>2+DIF>DEA]:')
    run(m_b,rank_surge,dates,close,high,etf,syms,'vr5>2 × 放量+超跌+动能')

    print('\n[超跌<-8%+量创10日新高+DIF>DEA] 2026alpha最高:')
    run(m_c,rank_surge,dates,close,high,etf,syms,'量创新高 × 放量+超跌+动能')
    run(m_c,rank_oversold,dates,close,high,etf,syms,'量创新高 × 超跌幅度')

    print('\n[超跌<-8%+量比vr5>1.5+DIF>DEA] 样本最多:')
    run(m_d,rank_surge,dates,close,high,etf,syms,'vr5>1.5 × 放量+超跌+动能')
    run(m_d,rank_oversold,dates,close,high,etf,syms,'vr5>1.5 × 超跌幅度')


if __name__=='__main__':
    main()
