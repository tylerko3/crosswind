# Hourly airport readings for each season, one request at a time.
import urllib.request,time,os
ST='BUF MDW LUK CLE BKL APA GRB CRG JAX MKC OPF OWD TEB PHL PIT SJC SFO BFI TPA BNA DCA BWI CLT OAK SAN MSP CQT HHR'.split()
for y in range(2026,2009,-1):
    f=f'obs/{y}.csv'
    if os.path.exists(f): continue
    u='https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?'+'&'.join('station='+s for s in ST)+f'&data=tmpf&data=relh&data=sknt&data=gust&data=p01i&data=wxcodes&year1={y}&month1=9&day1=1&year2={y+1}&month2=1&day2=12&tz=UTC&format=onlycomma&report_type=3'
    for a in range(4):
        try:
            t=time.time(); d=urllib.request.urlopen(urllib.request.Request(u,headers={'User-Agent':'crosswind/1.0'}),timeout=150).read()
            open(f,'wb').write(d); print(y,len(d),round(time.time()-t),flush=True); break
        except Exception as e: print(y,repr(e),flush=True); time.sleep(20)
    time.sleep(2)
