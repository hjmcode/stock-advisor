"""摘桃子 v5：针对优化B(均+0.55%, 但2022/23亏)的精细优化。
策略基础不变：真实行业 + 回踩买入 + 盘中止损8% + 收盘追踪止盈8% + 持60日。
新增5个信号质量维度（逐个测试，避免叠加过多过滤）：
  Q1: 板块信号连续性（要求连续2/3天满足主升浪，排除单日脉冲）
  Q2: 个股相对强度（个股20日涨幅 > 板块20日涨幅，选真龙头）
  Q3: 量能区间（量比1.2~2.5，排除天量见顶）
  Q4: 信号排名截断（只买当日评分Top N只，宁缺毋滥）
  Q5: 时间止损（买入后5日仍未盈利→离场，提高资金效率）
"""
import sys
import json
from collections import defaultdict
from pathlib import Path
import numpy as np

sys.stdout.reconfigure(encoding='utf-8')

SLIP=0.001; COMM=0.00025; COMM_MIN=5.0; STAMP=0.0005
MAX_HOLD=60; STOP=-0.08; TRAIL=0.08; TIME_STOP_DAYS=5


def sma(a,p):
    out=np.full(len(a),np.nan); c=np.cumsum(a)
    out[p-1:]=(c[p-1:]-np.concatenate(([0.0],c[:-p])))/p
    return out


def load():
    ind=json.load(open('data/stock-industry.json',encoding='utf-8'))['industries']
    stocks=[]
    for fp in sorted(Path('data/kline-cache').glob('*.json')):
        try:
            bars=json.load(open(fp,encoding='utf-8'))['bars']
            if len(bars)<250: continue
            sym=fp.stem
            stocks.append({'sym':sym,'dates':[b[0] for b in bars],
                'cl':np.array([b[2] for b in bars],float),
                'hi':np.array([b[3] for b in bars],float),
                'lo':np.array([b[4] for b in bars],float),
                'vol':np.array([b[5] for b in bars],float),
                'industry':ind.get(sym,''),'etf':sym[0] in ('5','1')})
        except Exception: continue
    return stocks


def prepare(stocks):
    for s in stocks:
        c=s['cl']; v=s['vol']
        s['ma5'],s['ma20'],s['ma60']=sma(c,5),sma(c,20),sma(c,60)
        s['vma20']=sma(v,20)


def build_sectors(stocks):
    sec=defaultdict(list)
    for s in stocks:
        if s['industry']: sec[s['industry']].append(s)
    return sec


def build_sector_index(sectors,dates):
    n=len(dates); out={}
    for k,members in sectors.items():
        if len(members)<5: continue
        d=np.zeros(n); cnt=np.zeros(n)
        for s in members:
            c=s['cl']; L=min(len(c),n)
            r=c[1:L]/c[:L-1]-1
            v=(r>-0.11)&(r<0.11)
            d[1:L]+=np.where(v,r,0); cnt[1:L]+=v
        out[k]=np.cumprod(np.r_[1.0,1+d[1:]/np.maximum(cnt[1:],1)])
    return out


def sector_active(idx,ma20,d_i,days=1):
    """板块连续days天满足：20日涨8%+创60日新高+站MA20"""
    if d_i<60 or np.isnan(ma20[d_i]): return False
    for dd in range(d_i-days+1,d_i+1):
        if dd<60: return False
        if not (idx[dd]/idx[dd-20]-1>0.08): return False
        if idx[dd]<np.max(idx[dd-60:dd]): return False
        if idx[dd]<=ma20[dd]: return False
    return True


def find_signals(stocks,sectors,sidx,sma20,d_i,cfg):
    out=[]
    for k,members in sectors.items():
        if k not in sidx or d_i<60: continue
        idx=sidx[k]
        if not sector_active(idx,sma20[k],d_i,cfg['sector_days']): continue
        up=sum(1 for s in members if len(s['cl'])>d_i and s['cl'][d_i]>s['cl'][d_i-1])
        if len(members)<5 or up/len(members)<0.65: continue
        sec_r20=idx[d_i]/idx[d_i-20]-1
        for s in members:
            c,v=s['cl'],s['vol']
            if len(c)<=d_i or c[d_i]<=s['ma60'][d_i]: continue
            vr=v[d_i]/s['vma20'][d_i] if s['vma20'][d_i]>0 else 0
            # 回踩买入基础条件
            if not (c[d_i-3]>s['ma20'][d_i-3] and c[d_i]<=s['ma5'][d_i]
                    and abs(c[d_i]/s['ma20'][d_i]-1)<0.03): continue
            r20=c[d_i]/c[d_i-20]-1
            # Q2: 相对强度
            if cfg['rel_strength'] and r20 <= sec_r20: continue
            # Q3: 量能区间
            if cfg['vol_range'] and not (1.2 <= vr <= 2.5): continue
            out.append((r20*min(vr,3),s,k))
    out.sort(key=lambda x:-x[0])
    # Q4: 只取前N只
    if cfg['max_picks']: out=out[:cfg['max_picks']]
    return out


def trade_exit(s,i,sidx,sma20,cfg):
    c=s['cl']
    entry=c[i]*(1+SLIP)
    shares=10000/entry
    cost=10000+max(10000*COMM,COMM_MIN)
    peak=entry
    for j in range(i+1,min(i+MAX_HOLD,len(c))):
        low,high=s['lo'][j],s['hi'][j]
        if low/entry-1<=STOP:
            px=entry*(1+STOP)*(1-SLIP); reason='止损'; break
        peak=max(peak,high)
        if peak>entry*1.03 and c[j]/peak-1<=-TRAIL:
            px=c[j]*(1-SLIP); reason='追踪止盈'; break
        if sidx[j]<sma20[j]:
            px=c[j]*(1-SLIP); reason='板块转弱'; break
        # Q5: 时间止损
        if cfg['time_stop'] and j-i>=TIME_STOP_DAYS and c[j]<=entry:
            px=c[j]*(1-SLIP); reason='时间止损'; break
    else:
        j=min(i+MAX_HOLD,len(c)-1); px=c[j]*(1-SLIP); reason='到期'
    gross=shares*px
    fee=max(gross*COMM,COMM_MIN)
    stamp=0 if s['etf'] else gross*STAMP
    return ((gross-fee-stamp)/cost-1)*100


def report(name,results):
    print(f'\n{name}')
    print('-'*95)
    all_r=[]
    for y,trades in results:
        if not trades:
            print(f'  {y}: 空仓'); continue
        a=np.array(trades); w,l=a[a>0],a[a<=0]
        print(f'  {y}: {len(a):>4}笔 胜率{len(w)/len(a)*100:>5.1f}% 均{a.mean():>+6.2f}% '
              f'合计{a.sum():>+7.0f} 盈亏比{w.mean()/abs(l.mean()) if len(w) and len(l) and l.mean()!=0 else 0:.2f}')
        all_r.extend(trades)
    if all_r:
        a=np.array(all_r)
        print(f'  合计 {len(a)}笔 胜率{np.sum(a>0)/len(a)*100:.1f}% 均{a.mean():.3f}% '
              f'正年{sum(1 for y,t in results if t and np.mean(t)>0)}/5 最好{a.max():.0f}% 最差{a.min():.1f}%')


def run(cfg,stocks,sectors,sidx,sma20,dates,years):
    results=[]
    for y in years:
        trades=[]
        for d_i in range(60,len(dates)-2):
            if dates[d_i][:4]!=y: continue
            sigs=find_signals(stocks,sectors,sidx,sma20,d_i,cfg)
            used=set()
            for _,s,k in sigs[:10]:
                if k in used: continue
                used.add(k)
                trades.append(trade_exit(s,d_i,sidx[k],sma20[k],cfg))
        results.append((y,trades))
    return results


def main():
    stocks=load(); dates=sorted(set(d for s in stocks for d in s['dates']))
    prepare(stocks); sectors=build_sectors(stocks)
    sidx=build_sector_index(sectors,dates)
    sma20={k:sma(v,20) for k,v in sidx.items()}
    print(f'{len(stocks)}只 {len(sectors)}行业 {len(dates)}日')
    years=['2022','2023','2024','2025','2026']
    base={'sector_days':1,'rel_strength':False,'vol_range':False,'max_picks':None,'time_stop':False}
    configs=[('基准(优化B)',base)]
    for d in (2,3):
        configs.append((f'Q1: 板块连续{d}天',{**base,'sector_days':d}))
    configs.append(('Q2: 个股强于板块',{**base,'rel_strength':True}))
    configs.append(('Q3: 量比1.2~2.5',{**base,'vol_range':True}))
    for n in (3,5,10):
        configs.append((f'Q4: 每日最多{n}只',{**base,'max_picks':n}))
    configs.append(('Q5: 5日时间止损',{**base,'time_stop':True}))
    configs.append(('Q1+Q2+Q4: 连续2天+相对强+最多5只',
                    {**base,'sector_days':2,'rel_strength':True,'max_picks':5}))
    configs.append(('Q1+Q3+Q4: 连续2天+量能+最多5只',
                    {**base,'sector_days':2,'vol_range':True,'max_picks':5}))

    for name,cfg in configs:
        report(name,run(cfg,stocks,sectors,sidx,sma20,dates,years))


if __name__=='__main__': main()
