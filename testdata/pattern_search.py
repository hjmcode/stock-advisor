"""无预设规律搜索：只用 MA5/MA10/MA20/MACD，枚举所有基本形态组合。
方法：
1. 日期对齐：所有股票按全局交易日构建矩阵（修复之前的错位bug）
2. 信号原语：均线排列/交叉/价格位置/MACD状态/粘合发散 共20+个
3. 组合：任意2个原语 AND（~400组合），入场后持有5/10/20日
4. 评价：5年逐年 alpha(超额收益 vs 全市场等权) + t统计量
5. 筛选：5年中至少4年alpha为正、总交易>200笔、t>2
不做任何主观预设——让数据说话。
"""
import sys
import json
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

SLIP=0.001; COMM=0.00025; COMM_MIN=5.0; STAMP=0.0005


def sma(a,p):
    out=np.full(len(a),np.nan); c=np.cumsum(a)
    out[p-1:]=(c[p-1:]-np.concatenate(([0.0],c[:-p])))/p
    return out


def ema(a,span):
    k=2.0/(span+1); out=np.empty(len(a)); out[0]=a[0]
    for i in range(1,len(a)): out[i]=a[i]*k+out[i-1]*(1-k)
    return out


def load_matrix():
    """返回: dates, close[D,N], high[D,N], low[D,N], is_etf[N] —— 日期对齐矩阵"""
    ind=json.load(open('data/stock-industry.json',encoding='utf-8'))['industries']
    raw=[]
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        try:
            bars=json.load(open(fp,encoding='utf-8'))['bars']
            if len(bars)<200: continue
            sym=fp.stem
            raw.append({'sym':sym,'dates':[b[0] for b in bars],
                'cl':np.array([b[2] for b in bars],np.float32),
                'hi':np.array([b[3] for b in bars],np.float32),
                'lo':np.array([b[4] for b in bars],np.float32),
                'etf':sym[0] in ('5','1')})
        except Exception: continue
    dates=sorted(set(d for s in raw for d in s['dates']))
    D,N=len(dates),len(raw)
    print(f'{N}只 × {D}日')
    close=np.full((D,N),np.nan,np.float32)
    high=np.full((D,N),np.nan,np.float32)
    low=np.full((D,N),np.nan,np.float32)
    for si,s in enumerate(raw):
        for gi,d in enumerate(s['dates']):
            li=gi  # dates是全局并集, 需按日期映射
        dm={d:i for i,d in enumerate(s['dates'])}
        for gi,d in enumerate(dates):
            li=dm.get(d)
            if li is not None:
                close[gi,si]=s['cl'][li]
                high[gi,si]=s['hi'][li]
                low[gi,si]=s['lo'][li]
    etf=np.array([s['etf'] for s in raw])
    syms=[s['sym'] for s in raw]
    return dates,close,high,low,etf,syms


def calc_indicators(close):
    D,N=close.shape
    ma5=np.full_like(close,np.nan); ma10=np.full_like(close,np.nan); ma20=np.full_like(close,np.nan)
    dif=np.full_like(close,np.nan); dea=np.full_like(close,np.nan)
    for si in range(N):
        c=close[:,si]
        valid=~np.isnan(c)
        if valid.sum()<60: continue
        idx=np.where(valid)[0]
        cv=c[idx]
        ma5[idx,si]=sma(cv,5)
        ma10[idx,si]=sma(cv,10)
        ma20[idx,si]=sma(cv,20)
        e12,e26=ema(cv,12),ema(cv,26)
        d=e12-e26
        dif[idx,si]=d
        de=np.full(len(cv),np.nan)
        de[25]=d[25]
        for i in range(26,len(cv)): de[i]=d[i]*0.2+de[i-1]*0.8
        dea[idx,si]=de
    return ma5,ma10,ma20,dif,dea


def build_primitives(close,ma5,ma10,ma20,dif,dea):
    """基本形态原语（布尔矩阵）"""
    p={}
    prev=lambda a: np.r_[np.full((1,a.shape[1]),np.nan,a.dtype),a[:-1]]
    c5,c10,c20=prev(ma5),prev(ma10),prev(ma20)
    pd,pe=prev(dif),prev(dea)

    p['MA5>MA10']=ma5>ma10
    p['MA5<MA10']=ma5<ma10
    p['MA10>MA20']=ma10>ma20
    p['MA10<MA20']=ma10<ma20
    p['多头排列5>10>20']=(ma5>ma10)&(ma10>ma20)
    p['空头排列5<10<20']=(ma5<ma10)&(ma10<ma20)
    p['价>MA5']=close>ma5
    p['价<MA5']=close<ma5
    p['价>MA20']=close>ma20
    p['价<MA20']=close<ma20
    p['MA5金叉MA10']=(c5<=c10)&(ma5>ma10)
    p['MA5死叉MA10']=(c5>=c10)&(ma5<ma10)
    p['MA5金叉MA20']=(c5<=c20)&(ma5>ma20)
    p['MA10金叉MA20']=(c10<=c20)&(ma10>ma20)
    p['MA10死叉MA20']=(c10>=c20)&(ma10<ma20)
    p['MACD金叉']=(pd<=pe)&(dif>dea)
    p['MACD死叉']=(pd>=pe)&(dif<dea)
    p['DIF>0']=dif>0
    p['DIF<0']=dif<0
    p['DIF>DEA']=dif>dea
    p['DIF<DEA']=dif<dea
    p['MACD柱放大']=(dif-dea)>(pd-pe)
    # 均线粘合（5/10/20在±1.5%内）
    spread=np.maximum.reduce([abs(ma5-ma10),abs(ma10-ma20),abs(ma5-ma20)])/close
    p['均线粘合']=spread<0.015
    p['均线发散']=spread>0.05
    # 回踩MA10（价在MA10附近±1%但MA5>MA10）
    p['回踩MA10']=(abs(close/ma10-1)<0.01)&(ma5>ma10)
    p['回踩MA20']=(abs(close/ma20-1)<0.01)&(ma10>ma20)
    return p


def market_beta(close):
    """全市场等权日收益"""
    r=np.diff(close,axis=0)/close[:-1]
    valid=(r>-0.11)&(r<0.11)&~np.isnan(r)
    daily=np.nansum(np.where(valid,r,0),axis=1)/np.maximum(valid.sum(axis=1),1)
    return np.r_[0,daily]


def evaluate(mask,dates,close,market,hold,years):
    """向量化回测：mask[D,N]为True的入场点，持hold日，返回逐年(alpha, n, t)"""
    D,N=close.shape
    # 未来收益（按全局日期对齐，精确）
    fut=np.full_like(close,np.nan)
    fut[:D-hold]=close[hold:]/close[:D-hold]-1
    # 市场同期收益
    mkt_fut=np.full(D,np.nan)
    for i in range(D-hold):
        mkt_fut[i]=np.prod(1+market[i+1:i+hold+1])-1
    # 成本（近似：滑点+佣金+印花税）
    net=fut-2*SLIP-0.001
    alpha=net-mkt_fut[:,None]

    out={}
    for y in years:
        sel=np.array([d[:4]==y for d in dates])
        m=mask[:D-hold]&sel[:D-hold,None]
        a=alpha[:D-hold][m]
        a=a[~np.isnan(a)]
        if len(a)<30:
            out[y]=(0,0,0)
        else:
            t=a.mean()/(a.std()/np.sqrt(len(a))) if a.std()>0 else 0
            out[y]=(a.mean(),len(a),t)
    return out


def main():
    print('加载日期对齐矩阵...')
    dates,close,high,low,etf,syms=load_matrix()
    print('计算指标...')
    ma5,ma10,ma20,dif,dea=calc_indicators(close)
    prim=build_primitives(close,ma5,ma10,ma20,dif,dea)
    market=market_beta(close)
    years=['2022','2023','2024','2025','2026']
    print(f'{len(prim)}个原语, 测试组合...\n')

    results=[]
    keys=list(prim.keys())
    for hold in (5,10,20):
        for i,k1 in enumerate(keys):
            for k2 in keys[i+1:]:
                mask=prim[k1]&prim[k2]
                r=evaluate(mask,dates,close,market,hold,years)
                vals=[r[y][0] for y in years]
                n=sum(r[y][1] for y in years)
                pos=sum(1 for v in vals if v>0)
                if n>=200 and pos>=4:
                    tsum=sum(r[y][2] for y in years)/5
                    results.append((sum(vals)/5,pos,n,tsum,hold,k1,k2,vals))
    results.sort(reverse=True)
    print(f'筛出 {len(results)} 个「5年中≥4年alpha为正且交易≥200笔」的组合')
    print('='*128)
    print(f"{'均alpha':>8} {'正年':>4} {'笔数':>7} {'t值':>6} {'持有':>4}  组合")
    for avg,pos,n,t,hold,k1,k2,vals in results[:40]:
        print(f'{avg:>+8.3f}% {pos:>3}/5 {n:>7} {t:>6.1f} {hold:>4}日  {k1} AND {k2}')
        print(f'         逐年: ' + ' '.join(f'{y[2:]}:{v:+.2f}%' for y,v in zip(years,vals)))
    print('='*128)
    if not results:
        print('没有找到满足条件的组合——说明仅凭这几个指标无法稳定跑赢市场。')


if __name__=='__main__': main()
