# How far the weather that arrives strays from the forecast, for 4-hour game windows. Learn on 2025, test on 2026.
import sys,json,os,numpy as np,warnings; sys.path.insert(0,'code'); warnings.simplefilter('ignore')
from data import load_obs,feels
M=['ncep_nbm_conus','best_match','ecmwf_ifs025','icon_seamless','gem_seamless']; LEADS=[0,1,3,5]+([7] if len([f for f in os.listdir('fc7') if f.endswith('json')])==8 else [])
SH=[0,.25,.5,.75,1]; hat=lambda x: np.column_stack([np.interp(x,SH,np.eye(5)[i]) for i in range(5)])
def windows(y,L):
    o=OBS[y]; W=[]
    for a in FC[y][M[0]]:
        ob={-(-t//3600)*3600:v for t,v in o[a].items()}; src=[(FC7 if L==7 else FC)[y].get(m,{}).get(a) for m in M]; T=FC[y][M[0]][a]['time']; s='' if L==0 else f'_previous_day{L}'
        g=lambda k:np.array([(h[k+s] if h else [None]*len(T)) for h in src],float)
        w,p,t=g('wind_speed_10m'),g('precipitation'),g('temperature_2m'); mix=lambda x:(x[0]+np.nanmean(x[1:],0))/2
        wm,tm=mix(w),mix(t); sh=mix(np.where(np.isnan(p),np.nan,(p>=.01)*1.))
        for i in range(len(T)-4):
            if (T[i]//3600)%24 not in(17,21,1): continue
            ys=[ob.get(T[i+k]) for k in(1,2,3,4)]
            if None in ys or np.isnan(wm[i:i+4]).any() or np.isnan(sh[i+1:i+5]).any(): continue
            W.append((wm[i:i+4].mean(),*sh[i+1:i+5],tm[i:i+4].mean(),np.mean([v[2] for v in ys]),np.mean([v[4]>=.01 for v in ys]),np.mean([v[0] for v in ys]),np.mean([feels(v[0],v[2],v[1]) for v in ys])))
    return np.array(W)
OBS={y:load_obs(y) for y in(2025,2026)}; FC={y:{m:json.load(open(f'fc/{m}_{y}.json')) for m in M} for y in(2025,2026)}
FC7={y:{m:json.load(open(f'fc7/{m}_{y}.json')) for m in M if os.path.exists(f'fc7/{m}_{y}.json')} for y in(2025,2026)}
RB=[0,.1,.25,.45,.65,.85]  # forecast rain share where the outcome odds are tabulated
rh=lambda x: np.column_stack([np.interp(x,RB,np.eye(len(RB))[i]) for i in range(len(RB))])
def fit(D):
    s,c=np.polyfit(D[:,0],D[:,6],1); hr=np.repeat(D[:,7],4); 
    ch=np.maximum.accumulate(np.clip(np.linalg.lstsq(hat(D[:,1:5].ravel()),hr,rcond=None)[0],0,1))
    w=s*D[:,0]+c; e=D[:,6]-w; sl=max(0,np.polyfit(w,abs(e),1)[0]); ic=np.mean(abs(e))-sl*w.mean(); q=np.quantile(e/(ic+sl*w),[.05,.15,.25,.35,.45,.55,.65,.75,.85,.95])
    r=np.interp(D[:,1:5],SH,ch).mean(1); H=rh(r); k=np.rint(D[:,7]*4).astype(int); P=np.array([[(H[:,b]*(k==j)).sum()+1e-9 for j in range(5)] for b in range(len(RB))]); P/=P.sum(1,keepdims=True)
    return dict(wind=(s,c),chance=ch,spread=(ic,sl),q=q,rain=P)
E_=json.load(open('calibration.json'))['effects']
def drops(D,F,p):
    e=E_[p]; w=F['wind'][0]*D[:,0]+F['wind'][1]; r=np.interp(D[:,1:5],SH,F['chance']).mean(1); cold=e['cold']*np.maximum(0,20-np.array([feels(t,max(a,0),None) for t,a in zip(D[:,5],w)]))/10
    mid=e['wind']*np.maximum(0,w-5)/10+e['rain']*r+cold
    W=np.maximum(0,w[:,None]+F['q'][None]*(F['spread'][0]+F['spread'][1]*w)[:,None]); wd=e['wind']*np.maximum(0,W-5)/10
    pr=rh(r)@F['rain']; val=wd[:,:,None]+e['rain']*np.array(SH)[None,None]; pp=np.repeat(pr[:,None,:]/10,10,1); n=len(D); v=val.reshape(n,-1); q=pp.reshape(n,-1); o=np.argsort(v,1); v=np.take_along_axis(v,o,1); cs=np.cumsum(np.take_along_axis(q,o,1),1)
    g=lambda a: v[np.arange(n),(cs<a-1e-9).sum(1).clip(0,v.shape[1]-1)]+cold
    act=e['wind']*np.maximum(0,D[:,6]-5)/10+e['rain']*D[:,7]+e['cold']*np.maximum(0,20-D[:,9])/10
    return mid,g(.1),g(.9),act
if __name__=='__main__':
    print('leads',LEADS)
    for L in LEADS:
        A,T=windows(2025,L),windows(2026,L); F=fit(A)
        for p in('QB','K'):
            m,l,h,a=drops(T,F,p); o=[]
            for lo,hi in((-1,3),(3,5),(5,9),(9,14),(14,99)):
                k=(m>=lo)&(m<hi)
                if k.sum()>=15: o.append(f"{lo}-{hi}: mid {m[k].mean():.1f} got {a[k].mean():.1f}, range {l[k].mean():.0f}-{h[k].mean():.0f} holds {((a[k]>=np.floor(l[k]))&(a[k]<=np.ceil(h[k]))).mean():.0%} (below {(a[k]<np.floor(l[k])).mean():.0%} above {(a[k]>np.ceil(h[k])).mean():.0%}) n{k.sum()}")
            print(L,p,len(T),' | '.join(o))
    # --- add ranges and week-ahead figures to calibration.json, fitted on both seasons
    J=json.load(open('calibration.json')); J.pop('gust',None); J['rainBins']=RB; J['range']={}; rd=lambda v,n=3:[round(float(x),n) for x in v]
    for L in LEADS:
        D=np.vstack([windows(2025,L),windows(2026,L)]); F=fit(D); J['range'][str(L)]=dict(spread=rd(F['spread']),wind=rd(F['q']),rain=[rd(r,4) for r in F['rain']])
        if L==7: J['wind']['7']=rd(F['wind']); J['rainChance']['7']=rd(F['chance'])
    c=[float((np.rint(D[:,7]*4)==j).mean()) for j in range(5)]; print('climatology',rd(c),'wet hours',D[:,7].mean())
    J['rainChance']['14']=[round(float(D[:,7].mean()),3)]*5; J['range']['14']=dict(J['range'][str(LEADS[-1])],rain=[rd(c,4)]*len(RB))
    json.dump(J,open('calibration_range.json','w'),indent=1); print(json.dumps(J)[:1500])
