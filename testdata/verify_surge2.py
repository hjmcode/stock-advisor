"""复核第二套最优配置(动能排序)净值合理性：逐月净值+逐年+极端单笔检查。"""
import sys
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')
sys.path.insert(0, 'testdata')
from vol_loader import load_matrix_with_vol
from pattern_search import calc_indicators, SLIP, COMM, COMM_MIN, STAMP

CAP=100000; TOPK=5
YEARS=['2022','2023','2024','2025','2026']


def run(mask,rank,dates,close,high,low,etf,syms,hold=30):
    D,N=close.shape
    start=next(i for i,d in enumerate(dates) if d[:4]=='2022')
    cash=float(CAP); pos=[]; eq=[]; trades=[]
    for gi in range(start,D):
        rem=[]
        for pp in pos:
            si=pp['si']
            if np.isnan(close[gi,si]):
                if gi>=pp['bi']+hold:
                    pr=sell(pp['shares'],pp['last'],si,etf); cash+=pr
                    trades.append((dates[pp['bi']],dates[gi],syms[si],(pr/pp['cost']-1)*100))
                else: rem.append(pp)
                continue
            px=close[gi,si]
            if gi>=pp['bi']+hold:
                pr=sell(pp['shares'],px,si,etf); cash+=pr
                trades.append((dates[pp['bi']],dates[gi],syms[si],(pr/pp['cost']-1)*100))
            else: rem.append(pp)
        pos=rem
        slots=TOPK-len(pos)
        if slots>0 and gi<D-1 and cash>=10000:
            idx=np.where(mask[gi]&~np.isnan(rank[gi])&~np.isnan(close[gi]))[0]
            if len(idx):
                for si_ in idx[np.argsort(-rank[gi,idx])[:slots]]:
                    if cash<10000: break
                    si_=int(si_)
                    entry=close[gi,si_]*(1+SLIP); cost=10000+max(10000*COMM,COMM_MIN)
                    cash-=cost
                    pos.append(dict(bi=gi,si=si_,shares=10000/entry,cost=cost,entry=entry,last=entry))
        eq.append(cash+sum(pp['shares']*close[gi,pp['si']] for pp in pos if not np.isnan(close[gi,pp['si']])))
    return np.array(eq),dates[start:],trades


def sell(sh,px,si,etf):
    gross=sh*px*(1-SLIP); fee=max(gross*COMM,COMM_MIN)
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
    vr20=vol/vma(20)
    bias20=close/ma20-1
    m=(bias20<-0.08)&(vr20>2.0)&(dif>dea)
    eq,ds,tr=run(m,dif-dea,dates,close,high,low,etf,syms)

    print(f'\n净值合理性检查：')
    print(f'  起点{eq[0]:,.0f} 终点{eq[-1]:,.0f} 最小{eq.min():,.0f} 最大{eq.max():,.0f}')
    print(f'  单日最大涨{np.max(np.diff(eq)/eq[:-1])*100:+.1f}% 单日最大跌{np.min(np.diff(eq)/eq[:-1])*100:+.1f}%')
    print(f'  净值序列nan数{np.isnan(eq).sum()} inf数{np.isinf(eq).sum()}')
    print(f'  交易{len(tr)}笔')

    print(f'\n逐年收益：')
    for y in YEARS:
        mask=np.array([d[:4]==y for d in ds])
        if mask.sum()>1:
            seg=eq[mask]
            ytr=[t for t in tr if t[0][:4]==y]
            win=sum(1 for t in ytr if t[3]>0)/len(ytr)*100 if ytr else 0
            print(f'  {y}: {seg[0]:,.0f}→{seg[-1]:,.0f} ({(seg[-1]/seg[0]-1)*100:+.1f}%) '
                  f'{len(ytr)}笔 胜率{win:.0f}%')

    rets=np.array([t[3] for t in tr])
    print(f'\n单笔收益分布：最差{rets.min():.1f}% 最好{rets.max():.1f}% '
          f'中位{np.median(rets):.1f}% 亏损笔占比{(rets<0).mean()*100:.0f}%')
    print('最大盈利5笔:',sorted([(round(t[3],1),t[2],t[0]) for t in tr],reverse=True)[:5])
    print('最大亏损5笔:',sorted([(round(t[3],1),t[2],t[0]) for t in tr])[:5])


if __name__=='__main__': main()
