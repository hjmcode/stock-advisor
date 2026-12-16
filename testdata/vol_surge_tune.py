"""底部放量模型细调：放量阈值×超跌阈值×持有期×分批，找稳健配置。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, SLIP, COMM, COMM_MIN, STAMP

CAP = 100000
TOPK = 5
YEARS = ['2022','2023','2024','2025','2026']


def run(mask, rank, dates, close, high, etf, syms, label, hold=20, partial=True):
    D,N=close.shape
    start=next(i for i,d in enumerate(dates) if d[:4]=='2022')
    cash=float(CAP); pos=[]; eq=[]; ntr=0
    for gi in range(start,D):
        rem=[]
        for pp in pos:
            si=pp['si']
            if np.isnan(close[gi,si]):
                if gi>=pp['bi']+hold:
                    cash+=sell(pp['shares'],pp['last'],si,etf); ntr+=1
                else: rem.append(pp)
                continue
            px=close[gi,si]
            if partial and not pp['pd'] and not np.isnan(high[gi,si]) and high[gi,si]>=pp['entry']*1.15:
                sh=pp['shares']*.5
                cash+=sell(sh,pp['entry']*1.15,si,etf)
                pp['shares']-=sh; pp['pd']=True
            if gi>=pp['bi']+hold:
                cash+=sell(pp['shares'],px,si,etf); ntr+=1
            else: rem.append(pp)
        pos=rem
        slots=TOPK-len(pos)
        if slots>0 and gi<D-1 and cash>=10000:
            idx=np.where(mask[gi]&~np.isnan(rank[gi])&~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi,idx])[:slots]]:
                    if cash<10000: break
                    si_=int(si_)
                    entry=close[gi,si_]*(1+SLIP)
                    cash-=10000+max(10000*COMM,COMM_MIN)
                    pos.append(dict(bi=gi,si=si_,shares=10000/entry,entry=entry,last=entry,pd=False))
        eq.append(cash+sum(pp['shares']*close[gi,pp['si']] for pp in pos if not np.isnan(close[gi,pp['si']])))
    eq=np.array(eq); ds=dates[start:]
    rets=np.diff(eq)/eq[:-1]
    sharpe=rets.mean()/(rets.std()+1e-9)*np.sqrt(252)
    mdd=(eq/np.maximum.accumulate(eq)-1).min()
    yr=[]
    for y in YEARS:
        m=np.array([d[:4]==y for d in ds])
        yr.append((eq[m][-1]/eq[m][0]-1)*100 if m.sum()>1 else 0)
    print(f'  {label:<40} 全期{eq[-1]/CAP-1:>+7.1%} 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% '
          f'{ntr:>4}笔 | '+' '.join(f'{y[2:]}{v:+.0f}%' for y,v in zip(YEARS,yr)))


def sell(sh,px,si,etf):
    gross=sh*px*(1-SLIP)
    fee=max(gross*COMM,COMM_MIN)
    return gross-fee-(0.0 if etf[si] else gross*STAMP)


def main():
    print('加载数据...')
    dates,close,high,low,vol,etf,syms=load_matrix_with_vol()
    ma5,ma10,ma20,dif,dea=calc_indicators(close)
    D,N=close.shape
    def vma(n):
        out=np.full_like(vol,np.nan)
        for i in range(n,D): out[i]=np.nanmean(vol[i-n:i],axis=0)
        return out
    v5,v20,v60=vma(5),vma(20),vma(60)
    vr20=vol/v20
    bias20=close/ma20-1
    rank_oversold=-bias20

    print('\n===== 底部放量细调：放量阈值×超跌阈值（持20日分批，超跌排序）=====')
    print('  全期 夏普 回撤 笔数 | 逐年22 23 24 25 26')
    for vr in [1.8,2.0,2.5,3.0]:
        for bias in [-0.08,-0.10,-0.12]:
            m=(bias20<bias)&(vr20>vr)&(dif>dea)
            run(m,rank_oversold,dates,close,high,etf,syms,
                f'放量vr20>{vr}&超跌{bias*100:.0f}%')

    print('\n===== 最佳信号 × 持有期 =====')
    m=(bias20<-0.08)&(vr20>2.0)&(dif>dea)
    for h in [10,15,25,30]:
        run(m,rank_oversold,dates,close,high,etf,syms,f'vr20>2&超跌8% × {h}日',hold=h)

    print('\n===== 最佳信号 × 分批开关 =====')
    run(m,rank_oversold,dates,close,high,etf,syms,'vr20>2&超跌8% × 不分批',partial=False)


if __name__=='__main__': main()
