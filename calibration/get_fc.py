# What forecasts said 0,1,3,5 days ahead at 12 airports: 2025 season to learn from, 2026 to test on.
import urllib.request,json,time,os
AP={'PHL':(39.873,-75.227),'BUF':(42.941,-78.736),'PIT':(40.485,-80.214),'CLE':(41.406,-81.852),'BWI':(39.173,-76.684),'MDW':(41.784,-87.755),'GRB':(44.479,-88.137),'MKC':(39.121,-94.597),'TEB':(40.859,-74.056),'BNA':(36.119,-86.689),'BFI':(47.530,-122.301),'APA':(39.570,-104.849)}
V=[v+s for v in('temperature_2m','wind_speed_10m','wind_gusts_10m','precipitation') for s in('','_previous_day1','_previous_day3','_previous_day5')]
for m in('ncep_nbm_conus','best_match','ecmwf_ifs025','icon_seamless','gem_seamless'):
    for a,b in(('2026-09-05','2026-12-23'),('2025-09-05','2026-01-05')):
        f=f'fc/{m}_{a[:4]}.json'
        if os.path.exists(f): continue
        u='https://previous-runs-api.open-meteo.com/v1/forecast?latitude='+','.join(str(x[0]) for x in AP.values())+'&longitude='+','.join(str(x[1]) for x in AP.values())+f'&hourly={",".join(V)}&models={m}&start_date={a}&end_date={b}&wind_speed_unit=mph&temperature_unit=fahrenheit&precipitation_unit=inch&timeformat=unixtime'
        t=time.time()
        try: d=json.load(urllib.request.urlopen(u,timeout=170))
        except Exception as e: print(m,a,repr(e),getattr(e,'read',lambda:b'')()[:200],flush=True); time.sleep(20); continue
        json.dump(dict(zip(AP,[x['hourly'] for x in d])),open(f,'w')); print(m,a,round(time.time()-t),{k:round(sum(z is None for z in d[0]['hourly'][k])/len(d[0]['hourly']['time']),2) for k in V},flush=True)
        time.sleep(18)
