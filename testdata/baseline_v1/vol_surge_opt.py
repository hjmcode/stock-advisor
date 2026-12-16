"""第二套底部放量模型深度优化：持有期×止损×排序×大盘过滤，目标2026转正+压回撤。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, market_beta, SLIP, COMM, COMM_MIN, STAMP

CAP = 100000
TOPK = 5
YEARS = ['2022','2023','2024','2025','2026']


def run(mask, rank, dates, close, high, low, etf, syms, label,
        hold=30, stop=None, breadth=None, partial=False):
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
            # 盘中止损（用low）
            if stop is not None and not np.isnan(low[gi,si]) and low[gi,si]<=pp['entry']*(1+stop):
                cash+=sell(pp['shares'],pp['entry']*(1+stop),si,etf); ntr+=1
                continue
            if partial and not pp['pd'] and not np.isnan(high[gi,si]) and high[gi,si]>=pp['entry']*1.15:
                sh=pp['shares']*.5
                cash+=sell(sh,pp['entry']*1.15,si,etf)
                pp['shares']-=sh; pp['pd']=True
            if gi>=pp['bi']+hold:
                cash+=sell(pp['shares'],px,si,etf); ntr+=1
            else: rem.append(pp)
        pos=rem
        slots=TOPK-len(pos)
        can=(breadth is None) or (breadth[gi]>=0.40)
        if slots>0 and can and gi<D-1 and cash>=10000:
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
    print(f'  {label:<38} 全期{eq[-1]/CAP-1:>+7.1%} 夏普{sharpe:.2f} 回撤{mdd*100:>6.1f}% '
          f'{ntr:>4}笔 | '+' '.join(f'{y[2:]}{v:+.0f}%' for y,v in zip(YEARS,yr)))


def sell(sh,px,si,etf):
    gross=sh*px*(1-SLIP); fee=max(gross*COMM,COMM_MIN)
    return gross-fee-(0.0 if etf[si] else gross*STAMP)


def main():
    print('加载数据...')
    dates,close,high,low,vol,etf,syms=load_matrix_with_vol()
    ma5,ma10,ma20,dif,dea=calc_indicators(close)
    D,N=close.shape
    z=lambda x:(x-np.nanmean(x))/(np.nanstd(x)+1e-9)
    def vma(n):
        out=np.full_like(vol,np.nan)
        for i in range(n,D): out[i]=np.nanmean(vol[i-n:i],axis=0)
        return out
    v20=vma(20)
    vr20=vol/v20
    bias20=close/ma20-1
    # 市场宽度
    breadth=np.nanmean(close>ma20,axis=1)

    ranks={
        '超跌幅度':-bias20,
        '放量强度':vr20,
        '动能':dif-dea,
        '超跌+放量':z(-bias20)+z(vr20),
        '超跌+放量+动能':z(-bias20)+z(vr20)+z(dif-dea),
    }
    m=(bias20<-0.08)&(vr20>2.0)&(dif>dea)

    print('\n===== 第二套优化（基准: 持30日/不分批/超跌排序）=====')
    print('  全期 夏普 回撤 笔数 | 逐年22 23 24 25 26')
    run(m,ranks['超跌幅度'],dates,close,high,low,etf,syms,'[基准]30日/超跌排序',hold=30)

    print('\n[A. 持有期微调]')
    for h in [22,25,28,32,35,40]:
        run(m,ranks['超跌幅度'],dates,close,high,low,etf,syms,f'持有{h}日',hold=h)

    print('\n[B. 加盘中止损（持30日）]')
    for s in [-0.08,-0.10,-0.12,-0.15]:
        run(m,ranks['超跌幅度'],dates,close,high,low,etf,syms,f'止损{s*100:.0f}%',hold=30,stop=s)

    print('\n[C. 换排序因子（持30日）]')
    for rn,rk in ranks.items():
        run(m,rk,dates,close,high,low,etf,syms,f'排序:{rn}',hold=30)

    print('\n[D. 大盘宽度过滤（持30日）]')
    run(m,ranks['超跌幅度'],dates,close,high,low,etf,syms,'宽度≥40%过滤',hold=30,breadth=breadth)

    print('\n[E. 组合: 最佳止损+宽度过滤]')
    run(m,ranks['超跌幅度'],dates,close,high,low,etf,syms,'止损-12%+宽度过滤',hold=30,stop=-0.12,breadth=breadth)


if __name__=='__main__': main()
