"""组合验证v2：第一套(回踩金叉) + 第二套(底部放量动能排序) 各50/50、30/70、70/30。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, build_primitives, SLIP, COMM, COMM_MIN, STAMP
from two_stage import rank_factor

CAP=100000; TOPK=5
YEARS=['2022','2023','2024','2025','2026']


def sell(sh,px,si,etf):
    gross=sh*px*(1-SLIP); fee=max(gross*COMM,COMM_MIN)
    return gross-fee-(0.0 if etf[si] else gross*STAMP)


def engine(mask,rank,dates,close,high,low,etf,syms,capital,hold,partial=False):
    D,N=close.shape
    start=next(i for i,d in enumerate(dates) if d[:4]=='2022')
    cash=float(capital); pos=[]; eq=[]
    per=10000
    for gi in range(start,D):
        rem=[]
        for pp in pos:
            si=pp['si']
            if np.isnan(close[gi,si]):
                if gi>=pp['bi']+hold:
                    cash+=sell(pp['shares'],pp['last'],si,etf)
                else: rem.append(pp)
                continue
            px=close[gi,si]
            if partial and not pp['pd'] and not np.isnan(high[gi,si]) and high[gi,si]>=pp['entry']*1.15:
                sh=pp['shares']*.5
                cash+=sell(sh,pp['entry']*1.15,si,etf)
                pp['shares']-=sh; pp['pd']=True
            if gi>=pp['bi']+hold:
                cash+=sell(pp['shares'],px,si,etf)
            else: rem.append(pp)
        pos=rem
        slots=TOPK-len(pos)
        if slots>0 and gi<D-1 and cash>=per:
            idx=np.where(mask[gi]&~np.isnan(rank[gi])&~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi,idx])[:slots]]:
                    if cash<per: break
                    si_=int(si_)
                    entry=close[gi,si_]*(1+SLIP)
                    cash-=per+max(per*COMM,COMM_MIN)
                    pos.append(dict(bi=gi,si=si_,shares=per/entry,entry=entry,last=entry,pd=False))
        eq.append(cash+sum(pp['shares']*close[gi,pp['si']] for pp in pos if not np.isnan(close[gi,pp['si']])))
    return np.array(eq)


global_dates=None
def report(eq,label):
    ds=global_dates[next(i for i,d in enumerate(global_dates) if d[:4]=='2022'):]
    rets=np.diff(eq)/eq[:-1]
    sharpe=rets.mean()/(rets.std()+1e-9)*np.sqrt(252)
    mdd=(eq/np.maximum.accumulate(eq)-1).min()
    yr=[]
    for y in YEARS:
        m=np.array([d[:4]==y for d in ds])
        yr.append((eq[m][-1]/eq[m][0]-1)*100 if m.sum()>1 else 0)
    print(f'  {label:<28} 收益{eq[-1]/CAP-1:>+7.1%} 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% | '
          +' '.join(f'{y[2:]}{v:+.0f}%' for y,v in zip(YEARS,yr)))


def main():
    global global_dates
    print('加载数据...')
    dates,close,high,low,vol,etf,syms=load_matrix_with_vol()
    global_dates=dates
    ma5,ma10,ma20,dif,dea=calc_indicators(close)
    D,N=close.shape
    def vma(n):
        out=np.full_like(vol,np.nan)
        for i in range(n,D): out[i]=np.nanmean(vol[i-n:i],axis=0)
        return out
    vr20=vol/vma(20)
    bias20=close/ma20-1
    # 第一套: 回踩MA20+MACD金叉, 分批15%, 持20日
    P={'回踩MA20':(np.abs(close/ma20-1)<0.01)&(ma10>ma20)}
    pdif=np.r_[np.full((1,N),np.nan,np.float32),dif[:-1]]
    pdea=np.r_[np.full((1,N),np.nan,np.float32),dea[:-1]]
    m1=P['回踩MA20']&(pdif<=pdea)&(dif>dea)
    r1=rank_factor('R5_综合',close,ma5,ma10,ma20,dif,dea)
    # 第二套: 底部放量, 动能排序, 持30日
    m2=(bias20<-0.08)&(vr20>2.0)&(dif>dea)
    r2=dif-dea

    print('\n===== 单独运行（10万，按各自定稿规则）=====')
    e1=engine(m1,r1,dates,close,high,low,etf,syms,CAP,20,partial=True)
    report(e1,'[第一套]回踩金叉+分批')
    e2=engine(m2,r2,dates,close,high,low,etf,syms,CAP,30,partial=False)
    report(e2,'[第二套]底部放量不分批')

    print('\n===== 组合（两套独立运行，资金按比例分配）=====')
    for w1 in [0.5,0.7,0.3]:
        c1=int(CAP*w1); c2=CAP-c1
        e1w=engine(m1,r1,dates,close,high,low,etf,syms,c1,20,partial=True)
        e2w=engine(m2,r2,dates,close,high,low,etf,syms,c2,30,partial=False)
        report(e1w+e2w,f'组合 第一套{w1*100:.0f}%+第二套{(1-w1)*100:.0f}%')


if __name__=='__main__': main()
