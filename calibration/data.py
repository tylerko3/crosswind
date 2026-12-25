import csv,json,os,pickle,math,calendar,time,collections as C,datetime as dt
from zoneinfo import ZoneInfo
AP={'BAL00':'BWI','BOS00':'OWD','BUF00':'BUF','CAR00':'CLT','CHI98':'MDW','CIN00':'LUK','CLE00':'BKL','DEN00':'APA','GNB00':'GRB','JAX00':'CRG','KAN00':'MKC','LAX97':'HHR','LAX99':'CQT','MIA00':'OPF','MIN98':'MSP','NAS00':'BNA','NYC01':'TEB','OAK00':'OAK','PHI00':'PHL','PIT00':'PIT','SDG00':'SAN','SEA00':'BFI','SFO00':'SFO','SFO01':'SJC','TAM00':'TPA','WAS00':'DCA'}
FIX={'OAK':'LV','SD':'LAC','STL':'LA','LAR':'LA','JAC':'JAX','WSH':'WAS'}
fx=lambda t:FIX.get(t,t)
def num(x):
    try: return float(x)
    except ValueError: return None
def feels(t,w,rh):
    if t<=50 and w>=3: return 35.74+.6215*t-35.75*w**.16+.4275*t*w**.16
    if t>=80 and rh:
        return max(t,-42.379+2.04901523*t+10.14333127*rh-.22475541*t*rh-.00683783*t*t-.05481717*rh*rh+.00122874*t*t*rh+.00085282*t*rh*rh-.00000199*t*t*rh*rh)
    return t
def load_obs(y):
    o=C.defaultdict(dict)
    for r in csv.DictReader(open(f'obs/{y}.csv')):
        w=num(r['sknt']); t=num(r['tmpf'])
        if w is None or t is None: continue
        ts=calendar.timegm(time.strptime(r['valid'],'%Y-%m-%d %H:%M'))
        w*=1.151; g=num(r['gust']); o[r['station']][ts]=(t,num(r['relh']),w,g*1.151 if g else None,num(r['p01i']) or 0,'SN' in r['wxcodes'])
    return o
def game_obs(o,k):
    if not o: return None
    x=[(ts,v) for ts,v in o.items() if k-1800<=ts<=k+3.4*3600]
    if len(x)<3: return None
    v=[b for _,b in x]; rain=[b for ts,b in x if ts>k+600]
    f=[feels(b[0],b[2],b[1]) for b in v]
    return dict(wmean=sum(b[2] for b in v)/len(v),wmax=max(b[2] for b in v),gust=max(b[3] or b[2] for b in v),rain=sum(b[4] for b in rain if not b[5]),precip=sum(b[4] for b in rain),wet=sum(b[4]>=.01 and not b[5] for b in rain)/len(rain),snow=sum(b[5] for b in v)/len(v),snowliq=sum(b[4] for b in rain if b[5]),feels=sum(f)/len(f),fmin=min(f),fmax=max(f),temp=v[0][0])
POS=('QB','RB','WR','TE','K','DST')
def build():
    pts=C.defaultdict(lambda:C.defaultdict(float)); n=lambda r,k: float(r.get(k) or 0)
    for y in range(2010,2027):
        for r in csv.DictReader(open(f'raw/p{y}.csv')):
            if r['season_type']!='REG': continue
            t=pts[(y,int(r['week']),fx(r['team']))]; p=r['position']
            if p in('QB','RB','WR','TE','FB'): t['RB' if p=='FB' else p]+=n(r,'fantasy_points_ppr')
            if p=='QB': t['att']+=n(r,'attempts'); t['yds']+=n(r,'passing_yards')
            if p=='K': t['K']+=3*n(r,'fg_made')+n(r,'fg_made_40_49')+2*(n(r,'fg_made_50_59')+n(r,'fg_made_60_'))-n(r,'fg_missed')+n(r,'pat_made')
            t['sk']+=n(r,'def_sacks'); t['to']+=n(r,'def_interceptions')+n(r,'fumble_recovery_opp'); t['dtd']+=n(r,'def_tds')+n(r,'special_teams_tds')+n(r,'fumble_recovery_tds')
    G=[]
    for g in csv.DictReader(open('raw/games.csv')):
        y=int(g['season'])
        if g['game_type']=='REG' and y>=2010 and g['home_score'] and g['gametime']:
            k=int(dt.datetime.fromisoformat(g['gameday']+'T'+g['gametime']).replace(tzinfo=ZoneInfo('America/New_York')).timestamp())
            G.append(dict(y=y,w=int(g['week']),k=k,h=fx(g['home_team']),a=fx(g['away_team']),hs=int(g['home_score']),as_=int(g['away_score']),roof=g['roof'],sid=g['stadium_id'],neutral=g['location']!='Home'))
    pa=lambda x: 10 if x==0 else 7 if x<7 else 4 if x<14 else 1 if x<21 else 0 if x<28 else -1 if x<35 else -4
    rows=[];obs={}
    for g in G:
        if g['y'] not in obs: obs={g['y']:load_obs(g['y'])}
        wx=None
        if g['roof'] in('outdoors',''):
            if g['neutral'] or g['sid'] not in AP: continue
            wx=game_obs(obs[g['y']].get(AP[g['sid']]),g['k'])
            if not wx: continue
        elif g['roof'] not in('dome','closed'): continue
        for t,o,opp_pts,home in((g['h'],g['a'],g['as_'],1),(g['a'],g['h'],g['hs'],0)):
            v=pts.get((g['y'],g['w'],t))
            if not v or not v['QB']: continue
            v=dict(v); v['DST']=v['sk']+2*v['to']+6*v['dtd']+pa(opp_pts)
            rows.append(dict(y=g['y'],w=g['w'],t=t,o=o,home=0 if g['neutral'] else home,wx=wx,sid=g['sid'],**{p:v.get(p,0) for p in POS}))
    # expected points: own season average elsewhere, times what the opponent allowed elsewhere
    by=C.defaultdict(list); al=C.defaultdict(list); lg=C.defaultdict(list)
    for r in rows: by[(r['y'],r['t'])].append(r); al[(r['y'],r['o'])].append(r); lg[r['y']].append(r)
    base={p:sum(r[p] for r in rows)/len(rows) for p in POS}; out=[]
    for r in rows:
        A=[x for x in by[(r['y'],r['t'])] if x is not r]; D=[x for x in al[(r['y'],r['o'])] if x is not r]
        if len(A)<5 or len(D)<5: continue
        r['res']={}
        for p in POS:
            l=sum(x[p] for x in lg[r['y']])/len(lg[r['y']]); a=(sum(x[p] for x in A)+3*l)/(len(A)+3); d=(sum(x[p] for x in D)+6*l)/(len(D)+6)
            r['res'][p]=(r[p]-(a+d-l))/l
        out.append(r)
    return out,base
if __name__=='__main__':
    t=time.time(); r,b=build(); pickle.dump((r,b),open('data.pkl','wb'))
    print(len(r),'team-games; outdoor',sum(x['wx'] is not None for x in r),{p:round(v,1) for p,v in b.items()},round(time.time()-t),'s'); print(C.Counter(x['y'] for x in r if x['wx']))
