import sys,json,time,urllib.request
AP=eval(open('code/get_fc.py').read().split('AP=')[1].split('\n')[0]); m,a,b=sys.argv[1:]
V=[v+'_previous_day7' for v in('temperature_2m','wind_speed_10m','wind_gusts_10m','precipitation')]
u='https://previous-runs-api.open-meteo.com/v1/forecast?latitude='+','.join(str(x[0]) for x in AP.values())+'&longitude='+','.join(str(x[1]) for x in AP.values())+f'&hourly={",".join(V)}&models={m}&start_date={a}&end_date={b}&wind_speed_unit=mph&temperature_unit=fahrenheit&precipitation_unit=inch&timeformat=unixtime'
for k in range(3):
    t=time.time()
    try:
        d=json.load(urllib.request.urlopen(u,timeout=170)); json.dump(dict(zip(AP,[x['hourly'] for x in d])),open(f'fc7/{m}_{a[:4]}.json','w')); print(m,a,round(time.time()-t),{x:round(sum(z is None for z in d[0]['hourly'][x])/len(d[0]['hourly']['time']),2) for x in V},flush=True); break
    except Exception as e: print(m,a,repr(e),flush=True); time.sleep(10)
