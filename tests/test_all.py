import io, json, os, pty, subprocess, sys, tempfile, threading, time, tty, unittest, urllib.request, urllib.error
from http.server import ThreadingHTTPServer
import numpy as np
APP=os.path.join(os.path.dirname(__file__),'..','app'); sys.path.insert(0,APP)
import recorder, signals, world
from recorder import *
from seismograph import App, handler
def cfg(d,**k): return {"latitude":35.08,"longitude":-106.65,"data_dir":d+"/drive/recordings","spare_dir":d+"/sd","keys_dir":d+"/keys","sensors":[{"name":"Vertical","station":"MEL1","channel":"MHZ","port":"/nope"}],**k}
def fill(app,t,v,rate=8.7):
    c=app.cfg["sensors"][0]
    for i in range(0,len(t),PER): app.store.append(c,t[i],pack(c,i//PER,t[i],rate,v[i:i+PER].astype(int)))
class T(unittest.TestCase):
    def setUp(s): s.d=tempfile.mkdtemp()
    def test_obspy_reads_our_files(s):
        import obspy
        a=App(cfg(s.d),start=False); t0=1798156800-500.25; t=t0+np.arange(9000)/8.7; v=np.random.randint(-32767,32767,9000)
        fill(a,t,v); st=obspy.Stream()
        for b,_,fs in os.walk(s.d):
            for f in fs: st+=obspy.read(os.path.join(b,f),format="MSEED")
        s.assertGreater(len({x.stats.starttime.julday for x in st}),0)
        st.merge(method=1); s.assertEqual(len(st),1); x=st[0]
        s.assertEqual((x.stats.station,x.stats.channel),("MEL1","MHZ")); s.assertAlmostEqual(x.stats.sampling_rate,8.7,4)
        s.assertAlmostEqual(x.stats.starttime.timestamp,t0,3); s.assertTrue((np.asarray(x.data)==v).all())
        tt,vv=a.sensors[0].window(t0,t[-1]+1); s.assertTrue((vv==v).all()); s.assertLess(abs(tt-t).max(),1e-3)
    def test_clock_jitter_gap_step(s):
        c=Clock(); r=np.random.default_rng(1); out=[]; true=1e9+np.arange(20000)/8.6956
        for t in true: out+=c.add(t+r.uniform(0,.016),0)
        e=np.array([o[0] for o in out])-true; s.assertEqual(len(out),20000); s.assertLess(e.std(),.004); s.assertLess(abs(e).max(),.03)
        n=len(out); more=[]
        for t in true[-1]+60+np.arange(400)/8.6956: more+=c.add(t,0)
        s.assertEqual(sum(o[2] for o in more),1); s.assertEqual(len(more),400)
    def test_serial_garbage_and_replug(s):
        m,sl=pty.openpty(); tty.setraw(m); tty.setraw(sl); d=cfg(s.d); d["sensors"][0]["port"]=os.ttyname(sl); a=App(d,start=False); x=a.sensors[0]; x.clock.WARM=1.0; x.start(); time.sleep(.3)
        os.write(m,b"123\n\r")
        for i in range(60): os.write(m,(b"%06d\n\r"%(i-30)) if i%10 else b"\xff\xfe#12 7\n\r"); time.sleep(.04)
        time.sleep(.3); s.assertEqual(x.bad,6); s.assertEqual(x.count,54); s.assertEqual(x.state,"Recording"); s.assertEqual(x.value,29)
        t,v=x.window(0,2e9); s.assertEqual(len(v),54)
        os.close(m); os.close(sl); time.sleep(.5); s.assertEqual(x.state,"Not connected"); s.assertEqual(len(x.window(0,2e9)[1]),54)
    def test_drive_missing_uses_sd_then_reads_both(s):
        a=App(cfg(s.d,mount=s.d+"/drive"),start=False); c=a.cfg["sensors"][0]; s.assertFalse(a.store.drive_ok())
        s.assertEqual(a.store.append(c,1e9,pack(c,0,1e9,8.7,list(range(96)))),s.d+"/sd"); a.store.mount=None
        s.assertIn("drive",a.store.append(c,1e9+96/8.7,pack(c,1,1e9+96/8.7,8.7,list(range(96,192)))))
        s.assertEqual(a.sensors[0].window(1e9-1,1e9+100)[1].tolist(),list(range(192)))
    def test_no_drive_yet_then_added(s):
        from unittest import mock
        c=cfg(s.d,mount=s.d+"/drive"); a=App(c,start=False); t=time.time()-7000+np.arange(20000)/8.7; f=s.d+"/fstab"; open(f,"w").write("UUID=x / ext4 defaults 0 1\n")
        fill(a,t,np.arange(20000)%50); s.assertFalse(a.status()["drive"]); s.assertFalse(a.store.drive_expected(f)); one=a.save(t[0]+60,t[0]+600,"On the card")["id"]; s.assertFalse(os.path.exists(s.d+"/drive"))
        open(f,"a").write(f"UUID=y {s.d}/drive ext4 defaults 0 2\n"); s.assertTrue(a.store.drive_expected(f))
        with mock.patch("os.path.ismount",return_value=True):          # the drive arrives
            fill(a,t+3000,np.arange(3000)); two=a.save(t[0]+3100,t[0]+3200,"On the drive")["id"]
            s.assertEqual({e["id"] for e in a.saved()},{one,two}); s.assertTrue(os.path.isdir(s.d+"/drive/saved/"+two)); s.assertGreater(len(a.sensors[0].window(t[0],t[0]+600)[0]),5000); a.describe(one,"still editable","",False)
    def test_half_record_after_power_cut(s):
        a=App(cfg(s.d),start=False); c=a.cfg["sensors"][0]; p=a.store.path(a.store.main,c,1e9)
        a.store.append(c,1e9,pack(c,0,1e9,8.7,[1]*96)); open(p,"ab").write(b"x"*100); a.store.append(c,1e9+20,pack(c,1,1e9+20,8.7,[2]*96))
        s.assertEqual(os.path.getsize(p),1024); s.assertEqual(len(a.sensors[0].window(1e9-1,1e9+90)[1]),192)
    def test_prune_only_old_day_files(s):
        a=App(cfg(s.d,days_to_keep=30),start=False); c=a.cfg["sensors"][0]; now=time.time()
        for age in (0,40): a.store.append(c,now-age*86400,pack(c,0,now-age*86400,8.7,[1]))
        keep=s.d+"/drive/recordings/notes.txt"; open(keep,"w").close(); a.store.prune()
        s.assertFalse(os.path.exists(a.store.path(a.store.main,c,now-40*86400))); s.assertTrue(os.path.exists(a.store.path(a.store.main,c,now))); s.assertTrue(os.path.exists(keep))
        a.store.keep=0; a.store.append(c,1e9,pack(c,0,1e9,8.7,[1])); a.store.prune(); s.assertTrue(os.path.exists(a.store.path(a.store.main,c,1e9)))
    def test_failed_write_is_retried(s):
        a=App(cfg(s.d),start=False); x=a.sensors[0]; x.clock.rate=8.7; real=a.store.append
        def no(*k): raise OSError("full")
        a.store.append=no; x.seg=[(1e9+i/8.7,i) for i in range(300)]; x.flush(); s.assertIn("full",x.error); s.assertEqual(len(x.seg),300)
        a.store.append=real; x.flush(); s.assertEqual(x.seg,[]); s.assertEqual(x.window(0,2e9)[1].tolist(),list(range(300)))
    def test_web_save_and_protection(s):
        import obspy
        a=App(cfg(s.d),start=False); t=1e9+np.arange(2000)/8.7; fill(a,t,np.arange(2000)); srv=ThreadingHTTPServer(("127.0.0.1",0),handler(a)); threading.Thread(target=srv.serve_forever,daemon=True).start(); u=f"http://127.0.0.1:{srv.server_port}"
        def post(o,h): return urllib.request.urlopen(urllib.request.Request(u+"/api/save",json.dumps(o).encode(),h))
        body={"start":1e9+10,"end":1e9+100,"title":"<b>x</b>"}
        for h in ({},{"Origin":"http://evil.example"}):
            with s.assertRaises(urllib.error.HTTPError) as e: post(body,h)
            s.assertEqual(e.exception.code,403)
        i1=json.load(post(body,{"Origin":u})); i2=json.load(post(body,{"Origin":u})); s.assertNotEqual(i1["id"],i2["id"])
        s.assertEqual(len(json.load(urllib.request.urlopen(u+"/api/saved"))),2)
        x=obspy.read(os.path.join(a.root(),i1["id"],"MEL1.MHZ.mseed"))[0]; s.assertAlmostEqual(x.stats.starttime.timestamp,1e9+10,0); s.assertEqual(x.data[0],87)
        with s.assertRaises(urllib.error.HTTPError) as e: post({**body,"start":5,"end":50},{"Origin":u})
        s.assertEqual(e.exception.code,400)
        with s.assertRaises(urllib.error.HTTPError) as e: urllib.request.urlopen(u+"/../../etc/passwd")
        s.assertEqual(e.exception.code,404)
    def test_public_page_is_view_only_and_hides_location(s):
        import public, gzip
        from unittest import mock
        c=cfg(s.d,place="Town",secret="xyzzy"); c["latitude"],c["longitude"]=35.08149,-106.65321; a=App(c,start=False); now=time.time(); t=now-3000+np.arange(25000)/8.7; fill(a,t,np.arange(25000)%50)
        g={"features":[{"id":str(i),"properties":{"mag":5,"place":"p","time":(now-9000)*1000,"type":"earthquake"},"geometry":{"coordinates":[x,y,10]}} for i,(x,y) in enumerate([(143,38),(-70,-30),(20,40)])]}
        os.makedirs(c["spare_dir"]); json.dump({q["id"]:q for q in world.parse(g,c["latitude"],c["longitude"])},open(c["spare_dir"]+"/world.json","w"))
        P=public.Public(c); srv=ThreadingHTTPServer(("127.0.0.1",0),public.handler(P)); threading.Thread(target=srv.serve_forever,daemon=True).start(); u=f"http://127.0.0.1:{srv.server_port}"
        def get(p): return urllib.request.urlopen(u+p)
        js=lambda p: json.loads(gzip.decompress(get(p).read()))
        text=json.dumps([js("/api/status"),js("/api/quakes")]); [s.assertNotIn(w,text) for w in ("35.08","106.65","xyzzy",s.d)]; [s.assertNotIn(w,js("/api/status")) for w in ("lat","lon")]
        for u2 in ("/api/quakes","/api/map"): s.assertEqual(len(js(u2)),3); [s.assertFalse({"km","deg","arrive"}&set(q)) for q in js(u2)]
        e=int((now-60)//10*10); r=js(f"/api/traces?start={e-600}&end={e}&filter=none"); s.assertTrue(any(x is not None for x in r["traces"][0]["lo"]))
        with mock.patch.object(P.app,"traces",side_effect=AssertionError("not cached")): js(f"/api/traces?start={e-600}&end={e}&filter=none&bins=9999&x=1")
        for p,code in ((f"/api/traces?start={e-601}&end={e}",400),(f"/api/traces?start={e-597}&end={e+3}",400),("/api/traces?start=0&end=600",400),("/api/traces?start=x&end=1",400),("/api/traces?start=1e999&end=9",400),("/api/saved",404),("/api/save",404),("/../recorder.py",404),("/demo.py",404)):
            with s.assertRaises(urllib.error.HTTPError) as er: get(p)
            s.assertEqual(er.exception.code,code,p)
        for m in ("POST","PUT","DELETE"):
            with s.assertRaises(urllib.error.HTTPError) as er: urllib.request.urlopen(urllib.request.Request(u+"/api/save",b"{}",{"Origin":u},method=m))
            s.assertIn(er.exception.code,(404,501))
        before={(b,f) for b,_,fs in os.walk(s.d) for f in fs}; js("/api/status"); s.assertEqual(before,{(b,f) for b,_,fs in os.walk(s.d) for f in fs})
    def test_public_data_is_the_same_wherever_the_station_is(s):
        import public
        now=time.time(); f=lambda i,m,lo,la,h,k="earthquake": {"id":i,"properties":{"mag":m,"place":"p","time":(now-h*3600)*1000,"type":k},"geometry":{"coordinates":[lo,la,10]}}
        new=[f("a",5,143,38,1),f("b",6,-70,-30,9),f("c",2.6,-107,34,9),f("d",2.6,140,36,9),f("e",None,-107,34,9)]; old=[f("f",2.6,-107,34,240),f("g",3,140,36,240),f("h",None,129,41,240,"nuclear explosion"),f("i",4.5,1,1,240)]
        def shown(la,lo):
            d=tempfile.mkdtemp(dir=s.d); c=cfg(d,place="Town"); c["latitude"],c["longitude"]=la,lo; os.makedirs(c["spare_dir"]); km=1000 if la>0 else 30000
            w={q["id"]:{**q,"done":True,"result":{"seen":True,"ratio":4.0,"sensor":"Vertical","wave":"P wave" if q["km"]<km else "surface waves"}} for q in world.parse({"features":new+old},la,lo)}
            json.dump(w,open(c["spare_dir"]+"/world.json","w")); json.dump(world.everything({"features":new}),open(c["spare_dir"]+"/world.json.map","w")); p=public.Public(c)
            return [p.quakes(),{k:v for k,v in p.status().items() if k!="now"},p.captures(),p.site()],set(w)
        (one,w1),(two,w2),(three,w3)=shown(35.08,-106.65),shown(35.7,139.7),shown(-60.0,10.0); s.assertNotEqual(w1,w2); s.assertEqual(one,two); s.assertEqual(one,three)
        L={q["id"]:q for q in one[0]}; s.assertEqual(set(L),set("abcdehi")); s.assertFalse(L["a"]["done"]); s.assertIsNone(L["a"]["result"]); s.assertEqual(L["b"]["result"],{"seen":True,"ratio":4.0,"sensor":"Vertical"}); s.assertFalse(L["c"]["checked"])
    def test_website_shows_only_published_captures(s):
        import public, website, gzip
        c=cfg(s.d,place="Town"); c["latitude"],c["longitude"]=35.08149,-106.65321; a=App(c,start=False); now=time.time(); t=now-3000+np.arange(25000)/8.7; fill(a,t,np.arange(25000)%50)
        q=world.parse({"features":[{"id":"q","properties":{"mag":5,"place":"p","time":(now-2700)*1000,"type":"earthquake"},"geometry":{"coordinates":[-107,34,10]}}]},c["latitude"],c["longitude"]); a.world.quakes={"q":q[0]}
        one=a.save(now-2800,now-2000,"Open one","q")["id"]; two=a.save(now-1900,now-1500,"Secret one")["id"]
        priv=ThreadingHTTPServer(("127.0.0.1",0),handler(a)); pub=ThreadingHTTPServer(("127.0.0.1",0),public.handler(public.Public(c))); R=website.Relay("127.0.0.1",pub.server_port); web=ThreadingHTTPServer(("127.0.0.1",0),website.handler(R))
        for x in (priv,pub,web): threading.Thread(target=x.serve_forever,daemon=True).start()
        P,U,W=(f"http://127.0.0.1:{x.server_port}" for x in (priv,pub,web))
        def post(p,o,origin=P,to=P): return json.load(urllib.request.urlopen(urllib.request.Request(to+p,json.dumps(o).encode(),{"Origin":origin})))
        def js(b,p): return json.loads(gzip.decompress(urllib.request.urlopen(b+p).read()))
        def code(b,p):
            with s.assertRaises(urllib.error.HTTPError) as e: js(b,p)
            return e.exception.code
        s.assertEqual(js(U,"/api/captures"),[])                                    # private until chosen
        for b in (U,W): s.assertEqual(code(b,"/api/capture?id="+one),404)
        with s.assertRaises(urllib.error.HTTPError): post("/api/describe",{"id":one,"title":"x","notes":"","public":True},"http://evil.example")
        with s.assertRaises(urllib.error.HTTPError): post("/api/describe",{"id":"../../etc","title":"x","notes":"","public":True})
        for to in (U,W):
            with s.assertRaises(urllib.error.HTTPError) as e: post("/api/describe",{"id":one,"title":"x","notes":"","public":True},to,to)
            s.assertIn(e.exception.code,(404,501))
        post("/api/describe",{"id":one,"title":"Open one","notes":"<b>hi</b>","public":True}); post("/api/describe",{"id":two,"title":"Secret one","notes":"hush","public":"yes"})
        post("/api/site",{"title":"My site","welcome":"","about":"abc"}); time.sleep(0); pub.RequestHandlerClass=public.handler(public.Public(c))  # skip the 30 s reuse
        got=js(W,"/api/captures"); s.assertEqual([x["id"] for x in got],[one]); s.assertEqual(got[0]["notes"],"<b>hi</b>"); s.assertEqual(js(W,"/api/site")["title"],"My site")
        tr=js(W,"/api/capture?id="+one); s.assertTrue(any(x is not None for x in tr["traces"][0]["lo"])); s.assertTrue(tr["traces"][0]["spec"])
        text=json.dumps([got,tr,js(W,"/api/site"),js(W,"/api/status")]); [s.assertNotIn(w,text) for w in ("35.08","106.65","hush","Secret",s.d,"mseed")]; s.assertEqual(set(got[0]["quake"]),{"mag","place","time","type","nuclear"})
        s.assertEqual(code(W,"/api/capture?id="+two),404); s.assertEqual(code(W,"/api/capture"),400); s.assertEqual(code(W,"/api/saved"),404); s.assertEqual(code(W,"/api/traces?start=x&end=1"),400)
        js(W,"/api/quakes"); pub.shutdown(); pub.server_close(); R.recent.clear()                                         # the recorder goes off
        s.assertEqual([x["id"] for x in js(W,"/api/captures")],[one]); js(W,"/api/capture?id="+one); s.assertEqual(code(W,"/api/status"),503)
        s.assertIn(b"<nav>",urllib.request.urlopen(W+"/").read())
        at=lambda p,h: urllib.request.urlopen(urllib.request.Request(W+p,headers={"Host":h})).read()
        for h in ("rocketman55.net","www.rocketman55.net","Rocketman55.net:80"): s.assertIn(b"<h1>Rocketman55.net</h1>",at("/",h))
        s.assertIn(b"<nav>",at("/","seismo.rocketman55.net"))
        at("/land.json","rocketman55.net")
        policy=lambda p,h: urllib.request.urlopen(urllib.request.Request(W+p,headers={"Host":h})).headers["Content-Security-Policy"]
        s.assertIn(b"<h1>Rocket launches</h1>",at("/launches","rocketman55.net")); s.assertIn("frame-src https://www.youtube-nocookie.com",policy("/launches","rocketman55.net"))
        for p,h in (("/","rocketman55.net"),("/","seismo.rocketman55.net")): s.assertNotIn("youtube",policy(p,h))    # only the launches page may show videos
        for p in ("/launches","/api/launches"):
            with s.assertRaises(urllib.error.HTTPError) as e: at(p,"seismo.rocketman55.net")
            s.assertEqual(e.exception.code,404,p)
        with s.assertRaises(urllib.error.HTTPError) as e: at("/api/quakes","rocketman55.net")
        s.assertEqual(e.exception.code,503)                    # allowed, but the recorder is off here
        with s.assertRaises(urllib.error.HTTPError): at("/api/space","seismo.rocketman55.net")
        for p in ("/live","/captures","/api/status","/api/captures","/splash.html"):
            with s.assertRaises(urllib.error.HTTPError) as e: at(p,"rocketman55.net")
            s.assertEqual(e.exception.code,404,p)
        R.fetch=lambda p,q:(200,gzip.compress(b"[]")); R.data("/api/captures",{}); R.fetch=lambda p,q:(503,b""); s.assertEqual(R.data("/api/capture",{"id":one})[0],503)   # made private: forgotten
    def test_filter_has_no_edge_spikes(s):
        a=App(cfg(s.d),start=False); t=1.7e9+np.arange(60000)/8.7; fill(a,t,np.random.default_rng(1).integers(-20,20,60000)+3000); r=a.traces(1.7e9+1800,1.7e9+5400,1000,"far",False)["traces"][0]
        v=np.abs([x for x in r["hi"] if x is not None]); s.assertGreater(len(v),990); s.assertLess(v[-5:].max(),2*v[5:-5].max()); s.assertLess(v[:5].max(),2*v[5:-5].max())
    def test_private_screen_only_at_home(s):
        import seismograph, http.client; from unittest import mock
        with mock.patch("socket.gethostname",return_value="seismo"):
            for h,c,ok in (("seismo.local:8080","192.168.1.7",1),("192.168.1.20:8080","192.168.1.7",1),("localhost:8080","127.0.0.1",1),("SEISMO:8080","10.0.0.4",1),("seismo.rocketman55.net","127.0.0.1",0),("evil.example:8080","192.168.1.7",0),("seismo.local:8080","8.8.8.8",0),(None,"192.168.1.7",0),("","127.0.0.1",0)): s.assertEqual(seismograph.allowed(h,c,"192.168.1.20"),bool(ok),(h,c))
            T="100.101.1.2"
            for h,c,here,ok in (("seismo:8080","100.99.3.4",T,1),("seismo.tail1234.ts.net:8080","100.99.3.4",T,1),(T+":8080","100.99.3.4",T,1),("seismo.tail1234.ts.net","127.0.0.1","127.0.0.1",0),("192.168.1.20:8080","100.99.3.4","192.168.1.20",0),("other.tail1234.ts.net","100.99.3.4",T,0),("seismo.evil.example","100.99.3.4",T,0),("seismo.rocketman55.net","100.99.3.4",T,0),("seismo.tail1234.ts.net","192.168.1.7","192.168.1.20",0),(T,"8.8.8.8",T,0)): s.assertEqual(seismograph.allowed(h,c,here),bool(ok),(h,c,here))
        srv=ThreadingHTTPServer(("127.0.0.1",0),handler(App(cfg(s.d),start=False))); threading.Thread(target=srv.serve_forever,daemon=True).start()
        for m,p in (("GET","/api/saved"),("GET","/"),("POST","/api/site")):
            c=http.client.HTTPConnection("127.0.0.1",srv.server_port); c.request(m,p,b"{}" if m=="POST" else None,{"Host":"evil.example","Origin":"http://evil.example"}); s.assertEqual(c.getresponse().status,403)
    def test_live_samples_and_startup_swing(s):
        x=recorder.Sensor(cfg(s.d)["sensors"][0],recorder.Store(cfg(s.d))); T0=1.8e9
        for i in range(60): x.line(T0+i/8.7,b"%d"%i)
        s.assertEqual([v for _,v in x.live(0)],list(range(60)))                         # shown while the clock still warms up
        for i in range(60,4000): x.line(T0+i/8.7,b"%d"%(i%30))
        l=x.live(0); s.assertLess(l[-1][0]-l[0][0],241); s.assertEqual(len(x.live(l[-3][0])),2); s.assertEqual(l[-1][1],3999%30); s.assertTrue(all(b[0]>a[0] for a,b in zip(l,l[1:])))
        t=np.concatenate([T0+np.arange(5000)/8.7,T0+700+np.arange(5000)/8.7]); v=np.sin(t)*100; v[5000:5050]=-11573; v[0]=9999
        p,steady=signals.peak(t,v,T0-60); s.assertLess(p,101); s.assertAlmostEqual(steady,T0+720,delta=.1); s.assertGreater(signals.peak(t[:9],v[:9],T0-60)[0],9000)
    def test_fine_detail_for_the_private_screen(s):
        import base64
        a=App(cfg(s.d),start=False); T0=time.time()-7200; t=T0+np.arange(60000)/8.7; v=(np.sin(t)*500).round(); fill(a,t,v); r=a.traces(T0,T0+600,2000,"none",False,True)["traces"][0]
        s.assertEqual(r["lo"],[]); s.assertAlmostEqual(len(r["t"]),5220,delta=2); s.assertEqual(max(r["v"])-min(r["v"]),1000)               # every sample is sent
        r=a.traces(T0,T0+3600,1000,"none",True,True)["traces"][0]; s.assertNotIn("t",r); s.assertEqual(len(r["lo"]),1000); z=r["spec"]; s.assertEqual(len(base64.b64decode(z["z"])),z["rows"]*z["cols"])
        r=a.traces(T0,T0+600,1000,"none",True)["traces"][0]; s.assertEqual(len(r["lo"]),1000); s.assertEqual(len(r["spec"]["z"]),300*48); s.assertIn("version",a.status())
    def test_nothing_lost_when_the_service_stops(s):
        # the real program, stopped by the system during the first seconds and later on
        for seconds in 6,28:
            d=tempfile.mkdtemp(); m,sl=pty.openpty(); tty.setraw(m); tty.setraw(sl); c={**cfg(d),"web_port":18000+seconds}; c["sensors"][0]["port"]=os.ttyname(sl); json.dump(c,open(d+"/c.json","w"))
            p=subprocess.Popen([sys.executable,os.path.join(APP,"seismograph.py"),d+"/c.json"],stderr=subprocess.DEVNULL); time.sleep(1.5); n=0; end=time.time()+seconds
            while time.time()<end: os.write(m,b"%06d\r\n"%n); n+=1; time.sleep(.1)
            p.terminate(); p.wait(8); got=App(c,start=False).sensors[0].window(0,9e9)[1]; s.assertGreaterEqual(len(got),n-3); s.assertEqual(got[-1],n-1)
    def test_flip_keeps_recordings(s):
        c=cfg(s.d); c["sensors"].append({"name":"Horizontal","station":"MEL2","channel":"MH1","port":"/no"}); a=App(c,start=False); T0=time.time()-3000; t=T0+np.arange(9600)/8.7; fill(a,t,np.arange(9600)%50); st=c["sensors"][0]["station"]; e=a.save(T0+10,T0+500,"old")
        os.makedirs(c["spare_dir"],exist_ok=True); json.dump({"q":{"time":T0,"result":{"sensor":"Vertical"}}},open(c["spare_dir"]+"/world.json","w"))
        s.assertTrue(recorder.flip_sensors(c)); h=[x for x in c["sensors"] if x["station"]==st][0]; s.assertEqual((h["name"],h["channel"][1:]),("Horizontal","H1")); s.assertEqual(c["sensors"][0]["name"],"Vertical")
        b=App(c,start=False); i=c["sensors"].index(h); s.assertGreater(len(b.sensors[i].window(T0,t[-1])[0]),9500); s.assertTrue(any(x is not None for x in b.capture(e)["traces"][i]["lo"])); s.assertEqual(b.world.quakes["q"]["result"]["sensor"],"Horizontal")
    def test_silent_sensor_is_reopened(s):
        # a fake port that says nothing until it has been opened again (as many times as told), and later falls silent
        import types; opens=[]; talk={"after":2,"on":True}; real=sys.modules.get("serial")
        class Port:
            def __init__(p,*q,**k): opens.append(p); p.n=len(opens); p.dtr=p.rts=True; p.in_waiting=0; p.i=0
            def __enter__(p): return p
            def __exit__(p,*q): p.closed_low=p.dtr is False
            def reset_input_buffer(p): pass
            def read(p,n):
                time.sleep(.01)
                if p.n<=talk["after"] or not talk["on"]: return b"" if p.n%2 else b"\xff\xfe\r\n"          # silence, or only rubbish
                p.i+=1; return b"%d\r\n"%p.i
        sys.modules["serial"]=types.SimpleNamespace(Serial=Port,SerialException=OSError)
        try:
            x=App(cfg(s.d),start=False).sensors[0]; x.QUIET=.3; x.start(); time.sleep(.15); s.assertEqual(x.state,"Waiting for data"); s.assertIsNone(x.silent())
            time.sleep(.45); s.assertEqual(x.state,"No data"); s.assertIsNotNone(x.status()["silent"]); s.assertEqual(x.reopened,1); s.assertIn("no readings",x.error); s.assertTrue(opens[0].closed_low)
            time.sleep(4); s.assertEqual((len(opens),x.state,x.error,x.silent()),(3,"Recording","",None))
            talk["on"]=False; time.sleep(.2); s.assertEqual(x.state,"No data"); time.sleep(.5); s.assertIsNotNone(x.silent()); talk["on"]=True; time.sleep(1.2); s.assertEqual((x.state,x.silent()),("Recording",None)); s.assertEqual(x.reopened,3)
        finally:
            sys.modules.pop("serial"); real and sys.modules.update(serial=real)
    def test_delete_a_stretch(s):
        c=cfg(s.d); c["sensors"][0].update(channel="MHZ",old_channels=["SHZ"]); old={**c,"sensors":[{**c["sensors"][0],"channel":"SHZ","old_channels":[]}]}
        mid=(time.time()//86400-1)*86400; t=mid-3000+np.arange(52200)/8.7; v=np.arange(52200)%9973; fill(App(old,start=False),t[:26112],v[:26112]); a=App(c,start=False); fill(a,t[26112:],v[26112:]); x=a.sensors[0]; e=a.save(mid-100,mid+100,"kept"); T,V=x.window(0,9e9); s.assertEqual(len(T),52200)
        for lo,hi in (mid-50.3,mid+61.7),(mid+500,mid+503),(t[0]-5,t[0]+20),(t[-1]-7,t[-1]+9):                      # over midnight, inside one record, both ends
            k=(T<lo)|(T>hi); n=a.erase(lo,hi)["samples"]; s.assertEqual(n,int((~k).sum())); T,V=T[k],V[k]; g,w=x.window(0,9e9); s.assertEqual(len(g),len(T)); s.assertTrue((w==V).all()); s.assertLess(np.abs(g-T).max(),.0002)
        s.assertEqual([f for _,_,z in os.walk(s.d) for f in z if f.endswith(".new")],[]); s.assertTrue(any(q is not None for q in a.capture(e)["traces"][0]["lo"])); [s.assertRaises(ValueError,a.erase,*q) for q in ((mid+500,mid+503),(5,5),(9,5),(0,9e9),(float("nan"),1))]
        import obspy; st=obspy.read(os.path.join(c["data_dir"],"*","XX","MEL1","*","*")); s.assertEqual(sum(len(q) for q in st),len(T))
        a.erase(T[0]-1,T[0]+80000); s.assertEqual(len(x.window(0,9e9)[0]),0)
        # while recording: what is only in memory goes too, and recording carries on
        z=time.time()-100
        for i in range(700): x.line(z+i/8.7,b"%d"%(i%50))
        s.assertGreater(len(x.seg),0); g=x.window(z,z+90)[0]; n=a.erase(z+30,z+200)["samples"]; s.assertEqual(n,int((g>=z+30).sum())); s.assertFalse(x.seg); s.assertLess(max(q[0] for q in x.live(0)),z+30)
        for i in range(700,900): x.line(z+i/8.7,b"7")
        x.flush(); g=x.window(z,z+300)[0]; s.assertEqual(int((g>z+30).sum()),200); y=App(c,start=False); y.sensors[0].line(z,b"1"); s.assertRaises(ValueError,y.erase,z-9,z+9)
        os.makedirs(s.d+"/x"); f=s.d+"/fstab"; c2={**c,"mount":s.d+"/x"}; open(f,"w").write("UUID=1 %s ext4 x 0 2\n"%c2["mount"]); q=recorder.Store(c2); q.drive_expected=lambda:recorder.Store.drive_expected(q,f); s.assertRaises(ValueError,q.erase,c["sensors"][0],1,2)
    def test_delete_a_saved_event(s):
        a=App(cfg(s.d),start=False); t=time.time()-3000+np.arange(9600)/8.7; fill(a,t,np.arange(9600)%50); e,k=a.save(t[10],t[900],"go"),a.save(t[10],t[900],"stay"); p=os.path.join(a.root(),e["id"]); srv=ThreadingHTTPServer(("127.0.0.1",0),handler(a)); threading.Thread(target=srv.serve_forever,daemon=True).start(); U="http://127.0.0.1:%d"%srv.server_port
        def post(path,d,o=U):
            try: return urllib.request.urlopen(urllib.request.Request(U+path,json.dumps(d).encode(),{"Origin":o} if o else {})).status
            except urllib.error.HTTPError as x: return x.code
        for o in "http://evil.example",None: s.assertEqual(post("/api/delete",{"id":e["id"]},o),403); s.assertEqual(post("/api/erase",{"start":t[0],"end":t[99]},o),403)
        for bad in "../drive","..","",k["id"]+"/..": s.assertEqual(post("/api/delete",{"id":bad}),400)
        s.assertEqual(len(a.saved()),2); s.assertEqual(post("/api/delete",{"id":e["id"]}),200); s.assertFalse(os.path.exists(p)); s.assertEqual([x["title"] for x in a.saved()],["stay"]); s.assertEqual(len(a.sensors[0].window(0,9e9)[0]),9600); s.assertEqual(post("/api/delete",{"id":e["id"]}),400)
        
        import io,contextlib
        with contextlib.redirect_stdout(io.StringIO()) as out: s.assertEqual(post("/api/save",{"start":t[200],"end":t[300],"title":"its\\nfake line"}),200); s.assertEqual(post("/api/erase",{"start":t[0]-1,"end":t[99]+.01}),200); time.sleep(.1)
        L=out.getvalue().splitlines(); s.assertEqual(len(L),2); s.assertIn("saved event",L[0]); s.assertIn("samples: 100 |",L[1]); s.assertEqual(len(a.sensors[0].window(0,9e9)[0]),9500); srv.shutdown()
        s.assertNotIn("do_POST",open(os.path.join(APP,"public.py")).read()); s.assertEqual(open(os.path.join(APP,"website.py")).read().count("do_POST"),1)      # the one way in is the sign-up of a phone
    def test_traces_lists_the_same_events_as_the_map(s):
        T0=time.time()-4000; f=lambda i,m,lo,la: {"id":i,"properties":{"mag":m,"place":"p","time":T0*1e3,"type":"earthquake"},"geometry":{"coordinates":[lo,la,None if i=="far" else 10]}}
        a=App(cfg(s.d),start=False); w=a.world; w.get=lambda url: {"features":[] if "query" in url else [f("big",6,140,40),f("near",2.6,-107,34),f("far",2.7,-150,61)]}; w.refresh(); w.check_all(); L={q["id"]:q for q in w.list()}
        s.assertEqual(set(L),{q["id"] for q in w.map()}); s.assertEqual({k for k,q in L.items() if q["checked"]},{"big","near"}); s.assertEqual({k for k,q in L.items() if q["done"]},{"big","near"}); s.assertIsNone(L["far"]["result"])
        for q in L.values(): s.assertGreater(q["arrive"]["surface"],T0); s.assertGreater(q["arrive"]["P"],T0)
        s.assertAlmostEqual(L["big"]["arrive"]["P"],w.quakes["big"]["arrive"]["P"],0); fill(a,T0+np.arange(9000)/8.7,np.arange(9000)%50); s.assertEqual(a.save(T0,T0+500,"x","far")["quake"]["mag"],2.7); s.assertIsNone(a.save(T0,T0+500,"x","nope")["quake"])
        import public; p=public.Public(a.cfg); P={q["id"]:q for q in p.quakes()}; s.assertEqual(set(P),set(L)); s.assertFalse(any({"km","arrive"}&set(q) for q in P.values())); s.assertEqual({k for k,q in P.items() if q["checked"]},{"big"}); s.assertFalse(P["big"]["done"])  # too early to say
    def test_each_world_lookup_can_fail_alone(s):
        f=lambda i,m,k="earthquake": {"id":i,"properties":{"mag":m,"place":"p","time":(time.time()-3600)*1e3,"type":k},"geometry":{"coordinates":[140,40,5]}}
        w=App(cfg(s.d),start=False).world; w.sensors=[]; quake,test,down=[f("a",6)],[f("n",5,"nuclear explosion")],set()
        def get(url):
            k="query" if "query" in url else "feed"
            if k in down: raise OSError("HTTP 503")
            return {"features":list(test if k=="query" else quake)}
        w.get=get; w.refresh(); s.assertEqual((set(w.quakes),w.nuclear),({"a","n"},"")); was=w.updated
        down.add("query"); quake.append(f("b",5)); time.sleep(.01); w.refresh(); s.assertEqual(set(w.quakes),{"a","b","n"}); s.assertEqual({q["id"] for q in w.recent},{"a","b"}); s.assertGreater(w.updated,was); s.assertEqual(w.error,""); s.assertIn("503",w.nuclear)
        down.clear(); test.append(f("n2",5,"nuclear explosion")); w.refresh(); s.assertEqual((set(w.quakes),w.nuclear),({"a","b","n","n2"},""))
        down.add("feed"); quake.append(f("c",5)); s.assertRaises(OSError,w.refresh); s.assertNotIn("c",w.quakes); s.assertEqual({q["id"] for q in w.recent},{"a","b"})
    def test_map_list(s):
        f=lambda i,m,la,lo,u: {"id":i,"properties":{"mag":m,"place":"p","time":1e12,"type":"earthquake","url":u},"geometry":{"coordinates":[lo,la,5]}}
        r=world.everything({"features":[f("a",2.6,50,10,"https://earthquake.usgs.gov/x"),f("b",6,40,140,"javascript:alert(1)")]}); s.assertIsNone(r[1]["url"])
        m={q["id"]:q for q in world.merge(r,[{**r[1],"done":True,"result":{"seen":True}},{**r[1],"id":"old","time":9e8,"done":True,"result":None}],35.08,-106.65)}
        s.assertEqual(set(m),{"a","b","old"}); s.assertFalse(m["a"]["checked"]); s.assertTrue(m["b"]["result"]["seen"]); s.assertAlmostEqual(m["b"]["km"],9500,delta=600)
    def test_channel_code_change_keeps_recordings(s):
        c=cfg(s.d); c["sensors"][0]["channel"]="SHZ"; a=App(c,start=False); t=time.time()-3000+np.arange(20000)/8.7; fill(a,t,np.arange(20000)%50); e=a.save(t[0]+10,t[0]+900,"old")
        s.assertTrue(recorder.fix_channels(c)); n=c["sensors"][0]; s.assertEqual((n["channel"],n["old_channels"]),("MHZ",["SHZ"])); s.assertFalse(recorder.fix_channels(c))
        b=App(c,start=False); t2=t[-1]+(1+np.arange(960))/8.7; fill(b,t2,np.arange(960)%50); g=b.sensors[0].window(t[0],t2[-1])[0]; s.assertGreater(len(g),20900); s.assertLess(np.diff(g).max(),.2)
        s.assertTrue(any(x is not None for x in b.capture(e)["traces"][0]["lo"])); s.assertIn("MEL1.MHZ.mseed",b.save(t2[0],t2[-1],"new")["files"])
        c["sensors"][0].update(channel="SHZ",old_channels=[]); fill(App({**c,"data_dir":s.d+"/f","spare_dir":s.d+"/g"},start=False),t,np.arange(20000)%50,50.0); s.assertFalse(recorder.fix_channels({**c,"data_dir":s.d+"/f","spare_dir":s.d+"/g"}))
    def test_website_needs_only_python(s):
        out=subprocess.run([sys.executable,"-I","-c","import sys; sys.path.insert(0,sys.argv[1]); import website; print([m for m in sys.modules if m.split('.')[0] in ('numpy','serial','recorder')])",APP],capture_output=True,text=True).stdout; s.assertEqual(out.strip(),"[]")
    def ringer(s,n=60000,f0=.612,z=.026,rate=8.7,t0=1.8e9):
        """Readings of a sensor that rings, with a 1 s bump every 10 minutes; also what a damped one would have given."""
        r=np.random.default_rng(2); x=np.cumsum(r.normal(0,3,n)); x-=signals.bandpass(np.arange(n)/rate,x,.0001,.02); x+=r.normal(0,6,n); x[2600::5220]+=1500; x[2604::5220]-=1500
        w=np.fft.rfftfreq(2*n,1/rate)/f0; X=np.fft.rfft(x,2*n); out=lambda z:np.fft.irfft(X/(1-w**2+2j*z*w)*w**2,2*n)[:n]
        return t0+np.arange(n)/rate,out(z),out(.7)
    def test_ringing_is_measured_and_taken_out(s):
        t,v,good=s.ringer(); f0,z=signals.ringing(t,v); s.assertAlmostEqual(f0,.612,delta=.01); s.assertLess(abs(np.log(z/.026)),.4)
        s.assertIsNone(signals.ringing(t,good)); s.assertIsNone(signals.ringing(t,np.random.default_rng(3).normal(0,9,len(t)))); s.assertIsNone(signals.ringing(t[:900],v[:900]))
        u=signals.unring(t,v,(f0,z)); k=slice(500,-500); e=lambda x:np.std(signals.bandpass(t,x-good,.3,3)[k]); s.assertLess(e(u),.15*e(v))
        a=App(cfg(s.d),start=False); fill(a,t,v); os.makedirs(s.d+"/sd",exist_ok=True); a.store.rings("MEL1",[0,[f0,z]]); g=lambda f:a.traces(t[2000],t[2000]+600,1000,f,True)["traces"][0]
        size=lambda x:np.median(np.abs([h for h in x["hi"] if h is not None])); s.assertLess(size(g("calm")),.5*size(g("none"))); s.assertEqual(len(g("calm")["hi"]),1000); s.assertTrue((a.sensors[0].window(t[0]-1,t[-1]+1)[1]==v[:len(v)].astype(int)).all())
        for f in("none","near","far","calm"): s.assertIsNotNone(g(f)["peak"])
    def test_ringing_is_remembered_and_a_change_starts_a_new_entry(s):
        st=recorder.Store(cfg(s.d)); x=recorder.Sensor(cfg(s.d)["sensors"][0],st); T=[time.time()]; s.assertIsNone(x.ring(T[0]))
        t,v,good=s.ringer(t0=time.time()-60000/8.7); x.window=lambda a,b:(t,v); x.tune(); s.assertAlmostEqual(x.ring(time.time())[0],.612,delta=.01); x.tune(); s.assertEqual(len(st.rings("MEL1")),1)
        x.window=lambda a,b:(t,good); x.tune(); s.assertEqual(len(st.rings("MEL1")),2); s.assertIsNone(x.ring(time.time()+1)); s.assertIsNotNone(x.ring(time.time()-3600)); x.window=lambda a,b:(t[:0],v[:0]); x.tune(); s.assertEqual(len(st.rings("MEL1")),2)
    def test_startup_swing_is_not_shaking(s):
        t=np.concatenate([1.8e9+np.arange(3000)/8.7,1.8e9+500+np.arange(3000)/8.7]); v=np.random.default_rng(1).integers(-20,20,6000).astype(float); q=v.copy(); v[3000:3015]=-12000
        w=signals.settled(t,v); s.assertLess(np.abs(w).max(),25); s.assertTrue((w[:3000]==q[:3000]).all() and (w[3040:]==q[3040:]).all()); v=q.copy(); v[1000:1040]=9000; s.assertTrue((signals.settled(t,v)==v).all())
    def test_empty_blocks_after_a_power_cut(s):
        a=App(cfg(s.d),start=False); c=a.cfg["sensors"][0]; z=time.time()-3000; p=a.store.path(a.store.main,c,z)
        for i in range(3): a.store.append(c,z+i*11,pack(c,i,z+i*11,8.7,[i]*96))
        d=open(p,"rb").read(); open(p,"wb").write(d[:512]+bytes(1024)+d[512:]); want=a.sensors[0].window(z-1,z+99)[1]; s.assertEqual(len(want),288)
        a.store.mend(c); s.assertEqual(open(p,"rb").read(),d); m=os.stat(p).st_mtime_ns; a.store.mend(c); s.assertEqual(os.stat(p).st_mtime_ns,m); s.assertTrue((a.sensors[0].window(z-1,z+99)[1]==want).all()); s.assertFalse(os.path.exists(p+".new"))
    def test_nothing_is_stored_before_the_clock_is_set(s):
        x=recorder.Sensor(cfg(s.d)["sensors"][0],recorder.Store(cfg(s.d)))
        for i in range(500): x.line(1.785e9+i/8.7,b"5")
        s.assertEqual(x.state,"Waiting for the clock"); s.assertEqual(len(x.window(0,2e9)[1]),0)
        for i in range(900): x.line(1.8e9+i/8.7,b"6")
        x.flush(); s.assertEqual(x.state,"Recording"); s.assertEqual(set(x.window(0,2e9)[1]),{6})
    # -- the Albuquerque station
    def abq(s,quakes_at,seed=5,gain=1.0,noise=9,n=150000,t0=None):
        """10 values a second for hours: noise, and for every (time, strength) a made-up P wave train that is the same each time."""
        t0=t0 or 1.8e9; r=np.random.default_rng(seed); t=t0+np.arange(n)/10; v=np.convolve(r.normal(0,noise,n+4),np.ones(3)/3,"same")[:n]
        for a,big in quakes_at:
            x=t-a; w=np.random.default_rng(77).normal(0,1,700); w=np.convolve(w,np.hanning(7),"same")*np.exp(-np.arange(700)/90); v=v+big*np.interp(x*10,np.arange(700),w,0,0)
        return t,v*gain
    def quake(s,t0,**k):
        lat,lon=38.,142.; at=lambda la,lo:{a:b and t0+b for a,b in world.travel(world.distance(la,lo,lat,lon),20).items()}
        return {"id":"x","time":t0,"mag":6.0,"place":"p","type":"earthquake","nuclear":False,"lat":lat,"lon":lon,"depth":20,"km":9000,"arrive":at(35.1,-106.65),**k}, at(35.1,-106.65), at(world.station.LAT,world.station.LON)
    def test_station_reads_the_same_as_obspy(s):
        import obspy, io, station
        for enc,ty in(("STEIM2","i4"),("STEIM1","i4")):
            r=np.random.default_rng(4); v=np.concatenate([np.cumsum(r.integers(-3,4,3000)),r.integers(-400,400,3000),r.integers(-2**27,2**27,2000),np.cumsum(r.integers(-9000,9000,3000))]).astype(ty)
            tr=obspy.Trace(v,{"network":"IU","station":"ANMO","channel":"BHZ","sampling_rate":40.,"starttime":obspy.UTCDateTime(1.8e9+.0195)}); b=io.BytesIO(); tr.write(b,format="MSEED",encoding=enc,reclen=512)
            R=list(station.records(b.getvalue())); s.assertTrue((np.concatenate([x[2] for x in R])==v).all()); s.assertAlmostEqual(R[0][0],1.8e9+.0195,3); s.assertEqual(R[0][1],40)
        s.assertRaises(ValueError,lambda:list(station.records(b"<html>"+b"x"*600)))
        t=np.arange(0,1200,1/40); f=lambda hz:np.std(station.thin(s.seed(np.sin(2*np.pi*hz*t)*9000,obspy),1.8e9,12000)[600:-600]); s.assertAlmostEqual(f(1),6364,delta=60); s.assertLess(f(8),30)
    def test_station_fetches_once_and_only_what_is_missing(s):
        import station
        now=time.time(); h=int(now//3600)-2; asked=[]; x=station.Station(s.d); c={"station":"ANMO","channel":"BHZ"}
        def fetch(a,b,upto=[(h+.5)*3600]):
            asked.append((a,b)); t=np.arange(np.ceil(a*10)/10,min(b,upto[0]),.1); return b"".join(pack(c,0,t[i],10,np.round(1000*np.sin(t[i:i+PER]))) for i in range(0,len(t),PER))
        x.fetch=fetch; s.assertFalse(x.load(h*3600,h*3600+3600) and False); t,v=x.window(h*3600+100,h*3600+1700); s.assertEqual(len(t),16001); s.assertLess(np.abs(v-1000*np.sin(t)).max(),40)
        s.assertEqual(x.lacks(h*3600,h*3600+3600),[]); fetch.__defaults__[0][0]=9e9; x.asked.clear(); s.assertTrue(x.load(h*3600,h*3600+3600)); s.assertGreater(asked[-1][0],h*3600+1700); t,v=x.window(h*3600,h*3600+3600); s.assertGreaterEqual(len(t),36000); s.assertLess(np.abs(v-1000*np.sin(t))[300:-300].max(),40)
        n=len(asked); x.load(h*3600,h*3600+3600); s.assertEqual(len(asked),n)
        def down(a,b): raise OSError("no internet")
        x.fetch=down; s.assertFalse(x.load((h-3)*3600,(h-3)*3600+60)); s.assertIn("no internet",x.error); n=len(asked); x.load((h-3)*3600,(h-3)*3600+60)
        open(x.path(5),"wb").write(b"x"); x.prune(); s.assertFalse(os.path.exists(x.path(5))); s.assertTrue(os.path.exists(x.path(h))); open(x.path(h),"wb").write(b"broken"); s.assertEqual(len(x.window(h*3600,h*3600+9)[0]),0)
        s.assertNotIn("35.",station.URL); s.assertNotIn("106",station.URL)
    def test_same_waves_are_detected_and_pinned(s):
        import station
        T=1.8e9+9000; q,here,there=s.quake(T); ref=s.abq([(there["P"]+2,900)]); R=lambda t,v:type("R",(),{"window":lambda _,a,b:(t[(t>=a)&(t<=b)],v[(t>=a)&(t<=b)])})()
        mine=lambda at,seed=6,n=300000: s.abq(at,seed=seed,n=n,t0=1.8e9-20000)
        def go(own,ref=ref,q=q):
            S=[type("S",(),{"cfg":{"name":n},"window":lambda _,a,b,o=o:(o[0][(o[0]>=a)&(o[0]<=b)],o[1][(o[0]>=a)&(o[0]<=b)])})() for n,o in own]; r=world.compare(S,q,world.check(S,q),R(*ref)); json.dumps(r); return r
        a=go([("Vertical",mine([(here["P"]+2,14)]))]); s.assertEqual((a["seen"],a["state"],a["pin"]["by"]),(True,"detected","here")); s.assertLess(abs(a["pin"]["at"]-here["P"]-2),3); s.assertLessEqual(a["chance"],station.LIMIT); s.assertTrue(a["tests"][0]["passed"])
        b=go([("Vertical",mine([]))]); s.assertEqual((b["seen"],b["state"],b["pin"]["by"]),(False,"different","abq")); s.assertLess(abs(b["pin"]["at"]-there["P"]-2),3); s.assertGreater(b["chance"],station.LIMIT)
        # shaking at the right moment is never enough, however strong
        bump=mine([]); k=(bump[0]>here["P"]-5)&(bump[0]<here["P"]+40); bump[1][k]+=np.random.default_rng(9).normal(0,200,k.sum()); c=go([("Vertical",bump)]); s.assertEqual((c["seen"],c["state"]),(False,"noisy")); s.assertGreater(c["ratio"],5)
        d=go([("Vertical",bump)],s.abq([],seed=8)); s.assertEqual((d["seen"],d["state"],d["pin"]),(False,"quiet",None))
        # a nuclear test is held to the same limit, and is compared even when Albuquerque hardly noticed it
        e=go([("Vertical",bump)],s.abq([],seed=8),{**q,"nuclear":True}); s.assertFalse(e["seen"])
        f=go([("Vertical",bump)],(np.zeros(0),np.zeros(0))); s.assertEqual((f["seen"],f["state"],f["abq"],f["pin"]),(False,None,None,None))
        g=go([("Vertical",s.abq([],n=11000,t0=here["P"]-600))]); s.assertEqual((g["seen"],g["state"]),(False,"short"))   # too little recording from before to tell
    def test_the_chance_counts_every_comparison(s):
        import station
        m=lambda k,n:{"alike":[k,n]}; s.assertEqual(station.verdict([]),(None,False,False)); s.assertEqual(station.verdict([m(0,999)]),(.001,True,True)); s.assertEqual(station.verdict([m(0,999)]*4),(.004,True,True))
        s.assertEqual(station.verdict([m(0,500)]*4)[1:],(False,False)); s.assertEqual(station.verdict([m(0,99999),m(900,999)])[1],True); s.assertEqual(station.verdict([m(9,999)])[1:],(False,True)); s.assertEqual(station.verdict([m(99,99)]*3)[0],1)
    def test_false_alarms_stay_near_the_limit(s):
        """The whole comparison at moments without a quake, in noise of an uneven kind."""
        import station
        T=1.8e9+9000; q,here,there=s.quake(T); ref=s.abq([(there["P"]+2,900)]); m=next(m for m in station.at_station(q,there,*ref) if m["wave"]=="P wave"); own=s.abq([],seed=21,n=900000,t0=1.8e9-70000); own[1][:]*=1+3*(np.sin(own[0]/900)>.8); low=0
        for x in range(60):
            d=-60*x; k=own[0]<here["P"]+d+600; r=station.same_waves(q,there,{a:b and b+d for a,b in here.items()},m,ref,(own[0][k],own[1][k])); low+=(1+r["alike"][0])/(1+r["alike"][1])<=.05
        s.assertLessEqual(low,8)
    def test_steps_are_told_from_quakes_by_albuquerque(s):
        import local
        a=1.8e9; r=np.random.default_rng(3); own=s.abq([],n=39000,t0=a-120); k=(own[0]>a+1000)&(own[0]<a+1012); own[1][k]+=r.normal(0,150,k.sum()); k=(own[0]>a+2000)&(own[0]<a+2030); own[1][k]+=r.normal(0,150,k.sum())
        ref=s.abq([],seed=9,n=39000,t0=a-120); k=(ref[0]>a+1990)&(ref[0]<a+2040); ref[1][k]+=r.normal(0,90,k.sum())
        x=local.find([own],ref,a,a+3600); s.assertEqual(len(x),1); s.assertLess(abs(x[0][0]-a-999),3); s.assertLess(abs(x[0][1]-a-1013),3)      # the second one was in Albuquerque too, so it was not a door
        s.assertEqual(local.find([own],(np.zeros(0),np.zeros(0)),a,a+3600),[]); s.assertEqual(local.find([],ref,a,a+3600),[]); cut=ref[0]<a+900; s.assertEqual(local.find([own],(ref[0][cut],ref[1][cut]),a,a+3600),[])   # nothing is claimed without Albuquerque
    def test_without_albuquerque_it_is_asked_again(s):
        a=App(cfg(s.d),start=False); w=a.world; n=int(14*3600*8.7); t=time.time()-14*3600+np.arange(n)/8.7; fill(a,t,np.random.default_rng(1).integers(-20,20,n)); q,_,_=s.quake(time.time()-3*3600); w.quakes={"x":q}
        def down(*k): raise OSError("off")
        w.station.fetch=down; w.check_all(); r=w.quakes["x"]["result"]; s.assertIsNone(r["abq"]); s.assertTrue(w.quakes["x"]["done"]); s.assertGreater(r["retry"],time.time()+500)
        c={"station":"ANMO","channel":"BHZ"}; w.station.fetch=lambda a,b:b"".join(pack(c,0,x[0],10,np.random.default_rng(int(x[0])).integers(-50,50,len(x))) for x in np.array_split(np.arange(a,min(b,time.time()-5),.1),int((b-a)*10/PER)+2)); w.station.asked.clear()
        w.check_all(); s.assertIsNone(w.quakes["x"]["result"]["abq"]); w.quakes["x"]["result"]["retry"]=0; w.check_all(); r=w.quakes["x"]["result"]; s.assertIsNotNone(r["abq"]); s.assertFalse(r["abq"]["seen"]); s.assertNotIn("own",w.arrivals(w.quakes["x"])["result"]); json.dumps(w.quakes)
        d=a.traces(time.time()-7200,time.time()-3600,500,"none",False,abq=True)["traces"]; s.assertEqual([x["name"] for x in d],["Vertical","Albuquerque"]); s.assertTrue(d[1]["lo"]); s.assertEqual(len(a.traces(time.time()-7200,time.time()-3600,500,"none",False)["traces"]),1)
    def seed(s,v,obspy):
        import io; b=io.BytesIO(); obspy.Trace(np.round(v).astype("i4"),{"sampling_rate":40.,"starttime":obspy.UTCDateTime(1.8e9)}).write(b,format="MSEED",encoding="STEIM2"); return b.getvalue()
    def test_public_match_with_albuquerque_shows_no_times_or_distances(s):
        import public
        P=public.Public(cfg(s.d)); q={"id":"x","time":1.8e9,"mag":6.,"lat":38.,"lon":142.,"depth":20}; w={"wave":"P wave","ratio":22.,"at":1.8e9+731,"top":1.8e9+735,"clear":True,"rival":None}
        r={"seen":True,"state":"detected","ratio":4.,"sensor":"Vertical","wave":"P wave","chance":.0011,"here":[{"at":1.8e9+733}],"due":[["P wave",1.8e9+731,1.8e9+800]],"abq":{"seen":True,"waves":[w]},"tests":[{"sensor":"Vertical","wave":"P wave","fit":.8,"alike":[0,900],"late":.4,"at":1.8e9+733,"top":1.8e9+736,"passed":True},{"sensor":"Horizontal","wave":"P wave","fit":.9,"alike":[99,900]}],"pin":{"at":1.8e9+733}}
        o=P.shown(q,r); s.assertEqual(set(o),{"seen","state","ratio","sensor","chance","abq","abq_seen","fit","both","abq_km"}); s.assertEqual((o["fit"],o["abq"],o["both"],o["abq_km"]%10),(.8,22.,False,0)); s.assertNotIn("18000007",json.dumps(o)); s.assertNotIn("P wave",json.dumps(o))
        o=P.shown(q,{**r,"abq":None,"tests":[],"seen":False,"state":None,"chance":None}); s.assertEqual((o["abq"],o["fit"],o["abq_seen"]),(None,None,False)); s.assertEqual(P.shown(q,{"seen":False,"ratio":2,"sensor":"Vertical"}),{"seen":False,"ratio":2,"sensor":"Vertical"})
    def test_travel_times_match_obspy(s):
        from obspy.taup import TauPyModel
        m=TauPyModel("iasp91")
        for d,z in ((3,10),(45.3,35),(83.7,10),(100,150)):
            a=min(x.time for x in m.get_travel_times(z,d,["ttbasic"]) if x.name[0] in "Pp"); s.assertLess(abs(world.travel(d,z)["P"]-a),1.5)
    def test_world_list_and_check(s):
        f=lambda i,t,mag,x,y,k="earthquake":{"id":i,"properties":{"mag":mag,"place":"p","time":t*1000,"type":k},"geometry":{"coordinates":[x,y,10]}}
        T0=1.7e9; q=world.parse({"features":[f("far",T0,6,143,38),f("tiny",T0,2.6,143,38),f("near",T0,2.6,-107,34.1),f("bomb",T0,None,129,41,"nuclear explosion")]},35.08,-106.65)
        s.assertEqual([x["id"] for x in q],["far","near","bomb"]);
        class S:
            cfg={"name":"Vertical"}
            def window(s2,a,b): k=(s2.t>=a)&(s2.t<=b); return s2.t[k],s2.v[k]
        r=np.random.default_rng(1); x=S(); x.t=T0-1000+np.arange(60000)/8.7; x.v=r.normal(0,9,60000)+14*np.sin(2*np.pi*x.t/6.1); a=q[0]["arrive"]["surface"]
        r=world.check([x],q[0]); s.assertEqual({m["wave"] for m in r["here"]},{"P wave","surface waves"}); s.assertLess(r["ratio"],4); s.assertEqual(len(r["due"]),2); x.v+=np.where((x.t>a)&(x.t<a+400),60*np.sin(2*np.pi*x.t/20),0); r=world.check([x],q[0]); s.assertGreater(r["ratio"],5); s.assertEqual(r["wave"],"surface waves")
        s.assertFalse(r["seen"]); s.assertEqual([m["wave"] for m in world.check([x],q[1])["here"]],["main shaking"]); json.dumps(r)     # strong shaking alone is not a detection
        # of two quakes at the same moment, the one that should be much stronger gets the credit
        big,small=world.parse({"features":[f("big",T0,6.8,-71.9,-31.5),f("small",T0+5,4.6,-71.9,-31.6)]},35.08,-106.65); m={"wave":"surface waves","at":small["arrive"]["surface"]}; s.assertEqual(world.stronger(small,m,[big,small])["id"],"big"); s.assertIsNone(world.stronger(big,m,[big,small]))
        s.assertAlmostEqual(world.expected({"mag":6,"km":111.19*80,"depth":10},"surface waves"),20*10**(6-1.66*np.log10(80)-.3),delta=1); s.assertAlmostEqual(np.log10(world.expected({"mag":5,"km":111.19*60,"depth":10},"P wave")),5-3.9,2); s.assertIsNone(world.expected({"mag":None,"km":9,"depth":1},"P wave"))
    def test_old_matches_are_worked_out_again(s):
        c=cfg(s.d); os.makedirs(c["spare_dir"]); q=lambda **r: {"time":time.time(),"done":True,"result":r}
        json.dump({"a":q(seen=True,ratio=4),"b":q(seen=False,ratio=1),"c":q(seen=True,method=world.METHOD),"d":{**q(),"result":None}},open(c["spare_dir"]+"/world.json","w")); w=world.World(c,[]); s.assertEqual({k for k,x in w.quakes.items() if not x["done"]},{"a","b"})
    def test_public_results_do_not_depend_on_where_the_station_is(s):
        import public
        now=time.time(); f=lambda i,m,lo,la,h: {"id":i,"properties":{"mag":m,"place":"p","time":(now-h*3600)*1000,"type":"earthquake"},"geometry":{"coordinates":[lo,la,10]}}
        G={"features":[f("a",6.8,-71.9,-31.5,9),f("b",4.7,-107,34,9),f("c",6.8,-71.9,-31.5,2)]}
        def shown(la,lo):
            d=tempfile.mkdtemp(dir=s.d); c=cfg(d,place="Hometown"); c["latitude"],c["longitude"]=la,lo; os.makedirs(c["spare_dir"]); at=now-9*3600+2400-la
            r={"seen":True,"state":"detected","ratio":9.0,"sensor":"Vertical","wave":"surface waves","chance":.002,"here":[{"at":at}],"due":[["surface waves",at,at+99]],"pin":{"at":at},"abq":{"seen":True,"waves":[{"wave":"surface waves","ratio":30.,"at":at,"clear":True}]},"tests":[{"sensor":"Vertical","wave":"surface waves","fit":.9,"alike":[0,int(la)*99],"at":at,"passed":True}]}
            json.dump({q["id"]:{**q,"done":True,"result":r} for q in world.parse(G,la,lo)},open(c["spare_dir"]+"/world.json","w")); json.dump(world.everything(G),open(c["spare_dir"]+"/world.json.map","w")); p=public.Public(c); return p.quakes(),p.status()["place"],p.site()["place"]
        one,two=shown(35.08,-106.65),shown(34.3,-107.9); s.assertEqual(one,two); s.assertEqual(one[1:],("Near Albuquerque, NM",)*2); L={q["id"]:q["result"] for q in one[0]}
        s.assertIsNone(L["c"]); s.assertEqual((L["a"]["state"],L["a"]["chance"]),("detected",.002))
    def test_local_noise_is_for_the_home_screen_only(s):
        import public
        s.assertNotIn("local",open(APP+"/public.py").read().replace("127.0.0.1","").replace("localhost","")); s.assertNotIn("/api/local",open(APP+"/website.py").read())
    def alerts(s,answer=None):
        """Alerts with a stand-in for the outside service. answer() may raise what the real one could."""
        import alert
        from unittest import mock
        c=cfg(s.d,alert_file=s.d+"/alert.json",place="Hometown"); json.dump({"service":"ntfy","topic":"TOPICKEY"},open(c["alert_file"],"w")); out=[]
        def opened(q,timeout=0): answer and answer(); out.append((q.full_url,json.loads(q.data))); return io.BytesIO(b"{}")
        m=mock.patch.object(alert.urllib.request,"build_opener",lambda *a:type("O",(),{"open":staticmethod(opened)})); m.start(); s.addCleanup(m.stop); return alert,c,out
    def test_each_site_opens_from_a_home_screen(s):
        import website
        from http.server import ThreadingHTTPServer
        class R: data=staticmethod(lambda p,q:(404,b""))
        h=ThreadingHTTPServer(("127.0.0.1",0),website.handler(R())); threading.Thread(target=h.serve_forever,daemon=True).start(); s.addCleanup(h.server_close); s.addCleanup(h.shutdown)
        def get(p,host): return urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{h.server_port}{p}",headers={"Host":host}))
        for host,name,start in(("seismo.rocketman55.net","Seismograph","/live"),("rocketman55.net","Rocketman55.net","/")):
            m=json.load(get("/manifest.webmanifest",host)); s.assertEqual((m["short_name"],m["start_url"],m["display"]),(name,start,"standalone")); r=get(m["icons"][0]["src"],host); s.assertEqual(r.headers["Content-Type"],"image/png"); s.assertIn("manifest-src 'self'",r.headers["Content-Security-Policy"]); b=r.read(); s.assertEqual(b[:4],b"\x89PNG"); s.assertIn(name.encode(),get(start,host).read())
    def test_one_alert_for_each_new_detection(s):
        from unittest import mock
        alert,c,out=s.alerts(); now=time.time(); os.makedirs(c["spare_dir"]); json.dump({"since":now-9e5,"sent":[],"waiting":[]},open(c["spare_dir"]+"/alerts.json","w"))
        def quake(i,h,lat=38.,**k): q=s.quake(now-h*3600)[0]; return i,{**q,"id":i,"lat":lat,"place":"Honshu, Japan","done":False,"result":None,**k}
        w=world.World(c,[]); w.station.load=w.station.prune=lambda *a:None; yes={"seen":True,"chance":1/1234,"abq":{"seen":True},"state":"detected","method":world.METHOD}; no={**yes,"seen":False,"chance":.3}
        w.quakes=dict([quake("new",5),quake("not",6,10.),quake("old",40,20.),quake("again",7,30.,result={**yes,"method":15}),quake("waited",8,-10.,result={"seen":False,"abq":None,"own":{"x":1}}),quake("bomb",5,41.,nuclear=True,mag=None,place="North Korea")])
        go=lambda w:mock.patch.multiple(world,check=lambda *a:{"x":1},compare=lambda S,q,*a:dict(no if q["id"]=="not" else yes))
        with go(w): w.check_all(); w.alerts.flush(); w.check_all(); w.alerts.flush()
        s.assertEqual(sorted(x["id"] for x in w.alerts.book["sent"]),["bomb","new","waited"]); s.assertEqual(len(out),3); text=" ".join(o[1]["message"] for o in out); s.assertIn("a nuclear test: North Korea",text); s.assertIn("a quake, magnitude 6.0: Honshu, Japan",text); s.assertIn("1 in 1,200.",text)
        for bad in("km","35.","106","Rio","Vertical","Albuquerque","KEY"): s.assertNotIn(bad,text)
        # after an update with another way of comparing, and after the survey renamed one, nothing is sent again
        w=world.World(c,[]); w.station.load=w.station.prune=lambda *a:None
        for q in w.quakes.values(): q["done"]=False
        q=w.quakes.pop("new"); w.quakes["renamed"]={**q,"id":"renamed","time":q["time"]+3,"result":None}
        with go(w): w.check_all(); w.alerts.flush()
        s.assertEqual(len(out),3)
    def test_alerts_start_when_turned_on(s):
        alert,c,out=s.alerts(); q=s.quake(time.time()-3600)[0]; a=alert.Alerts(c); s.assertTrue(a.ready()); a.add(q,.001); a.flush(); s.assertEqual(out,[])
        q["time"]=time.time()+1; a.add(q,.001); a.flush(); s.assertEqual(len(out),1); os.remove(c["alert_file"]); s.assertFalse(a.ready()); s.assertFalse(a.status()["on"]); a.add({**q,"id":"y","lat":0},.001); a.flush(); s.assertEqual(len(out),1); s.assertRaises(ValueError,a.test)
    def test_failed_alerts(s):
        import contextlib
        fail=[urllib.error.URLError("KEY")]; alert,c,out=s.alerts(lambda:fail and (_ for _ in ()).throw(fail[0])); log=io.StringIO(); a=alert.Alerts(c); a.ready(); q=lambda i:{**s.quake(time.time()+i)[0],"id":str(i),"lat":i*2.}
        with contextlib.redirect_stdout(log):
            a.add(q(1),.001); a.flush(); s.assertEqual(len(a.book["waiting"]),1); s.assertIn("reached",a.status()["error"])                       # no internet: kept, also through a restart
            a=alert.Alerts(c); fail[:]=[urllib.error.HTTPError("https://x/KEY",503,"KEY",{},None)]; a.flush(); s.assertEqual(len(a.book["waiting"]),1); fail.clear(); a.flush(); s.assertEqual((len(out),a.book["waiting"],a.error),(1,[],""))
            for f in urllib.error.HTTPError("https://x/KEY",400,"KEY",{},None),TimeoutError("KEY"): fail[:]=[f]; a.add(q(2+len(a.book["sent"])),.001); a.flush(); s.assertEqual(a.book["waiting"],[]); s.assertTrue(a.error)                  # refused, or perhaps already sent: once only
            fail.clear(); a.flush(); s.assertEqual(len(out),1)
            for i in range(10,40): a.add(q(i),.001)
            a.flush(); s.assertEqual(len(out),alert.MOST)
        s.assertNotIn("KEY",log.getvalue()+json.dumps(a.status())+open(a.file).read())
    def test_the_test_alert_and_what_the_screen_shows(s):
        alert,c,out=s.alerts(); a=alert.Alerts(c); a.test(); s.assertEqual(out,[("https://ntfy.sh/",{"topic":"TOPICKEY","title":"Seismograph","message":alert.TEST})]); s.assertRaises(ValueError,a.test); s.assertEqual(len(out),1)
        json.dump({"service":"ntfy"},open(c["alert_file"],"w")); a.tested=0; s.assertRaises(ValueError,a.test)
        json.dump({"service":"ntfy","topic":"TOPICKEY"},open(c["alert_file"],"w")); x=App(c,start=False); s.assertTrue(x.status()["alert"]["on"]); s.assertNotIn("KEY",json.dumps(x.status())); import public; s.assertNotIn("alert",json.dumps(public.Public(c).status()))
    def test_push_is_encrypted_as_in_the_standard(s):
        """The worked example of RFC 8291, appendix A."""
        import push; from cryptography.hazmat.primitives.asymmetric import ec, utils; from cryptography.hazmat.primitives import hashes
        out=push.encrypt(b"When I grow up, I want to be a watermelon",push.unb64("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"),push.unb64("BTBZMqHH6r4Tts7J_aSIgg"),push.private(push.unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")),push.unb64("DGv6ra1nlYgDCS1FRnbzlw"))
        s.assertEqual(push.b64(out),"DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
        key=push.private(b"\1"*32); head,claim,sig=push.signed(key,"https://web.push.apple.com/abc")[8:].split(",")[0].split("."); c=json.loads(push.unb64(claim)); s.assertEqual((c["aud"],c["sub"]),("https://web.push.apple.com",push.SITE)); s.assertTrue(0<c["exp"]-time.time()<86400)
        r=push.unb64(sig); s.assertEqual(len(r),64); key.public_key().verify(utils.encode_dss_signature(int.from_bytes(r[:32],"big"),int.from_bytes(r[32:],"big")),f"{head}.{claim}".encode(),ec.ECDSA(hashes.SHA256()))
    def phone(s,where="https://web.push.apple.com/SECRET1"):
        """A made-up phone: what it sends when it signs up, and how it reads an alert."""
        import push; from cryptography.hazmat.primitives import hashes; from cryptography.hazmat.primitives.asymmetric import ec; from cryptography.hazmat.primitives.ciphers.aead import AESGCM; from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        k=ec.generate_private_key(ec.SECP256R1()); auth=os.urandom(16); me=push.point(k); h=lambda key,salt,info,n:HKDF(hashes.SHA256(),n,salt,info).derive(key)
        def read(b):
            salt,them=b[:16],b[21:86]; ikm=h(k.exchange(ec.ECDH(),ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),them)),auth,b"WebPush: info\0"+me+them,32)
            return json.loads(AESGCM(h(ikm,salt,b"Content-Encoding: aes128gcm\0",16)).decrypt(h(ikm,salt,b"Content-Encoding: nonce\0",12),b[86:],None)[:-1])
        return {"endpoint":where,"expirationTime":None,"keys":{"p256dh":push.b64(me),"auth":push.b64(auth)}},read
    def pushes(s):
        """A recorder whose alerts go to a stand-in for Apple's service. fail holds what it answers instead of yes."""
        import alert; from unittest import mock
        out,fail=[],[]
        def opened(q,timeout=0):
            if fail: raise fail[0]
            out.append((q.full_url,q.data,{k.lower():v for k,v in q.headers.items()})); return io.BytesIO(b"")
        c=cfg(s.d,alert_file=s.d+"/alert.json"); m=mock.patch.object(alert.urllib.request,"build_opener",lambda *a:type("O",(),{"open":staticmethod(opened)})); m.start(); s.addCleanup(m.stop); return c,out,fail
    def test_a_phone_signs_up_through_both_pis(s):
        import public, website, contextlib, http.client
        from http.server import ThreadingHTTPServer
        from unittest import mock
        c,out,fail=s.pushes(); log=io.StringIO(); up=[]
        def run(h): x=ThreadingHTTPServer(("127.0.0.1",0),h); threading.Thread(target=x.serve_forever,daemon=True).start(); s.addCleanup(x.server_close); s.addCleanup(x.shutdown); up.append(x); return x.server_port
        app=App(c,start=False); home=run(handler(app)); c["web_port"]=home; site=run(website.handler(website.Relay("127.0.0.1",run(public.handler(public.Public(c))))));
        def ask(port,path,d,host=None,origin=None,slow=True,method="POST"):
            host=host or f"localhost:{port}"; [slow and setattr(x,"joined",0) for x in up]; k=http.client.HTTPConnection("127.0.0.1",port); k.request(method,path,d if isinstance(d,bytes) else json.dumps(d),{"Host":host,"Origin":origin or "http://"+host}); r=k.getresponse(); b=r.read(); return r.status,(json.loads(b) if b[:1]==b"{" else {})
        join="/api/alerts/join"; me,read=s.phone(); go=lambda code,phone=me,**k:ask(site,join,{"code":code,"phone":phone},**k)
        with contextlib.redirect_stdout(log):
            s.assertEqual(go("AAAA-AAAA")[0],403); s.assertEqual(out,[])                                       # nobody asked for a code
            code=ask(home,"/api/alert",{"do":"code"})[1]["code"]; s.assertRegex(code,r"^[A-Z2-9]{4}-[A-Z2-9]{4}$"); bad="AAAA-AAAA" if code[0]!="A" else "BBBB-BBBB"
            s.assertEqual(go(bad),(403,{"error":"That code is not right. Please check it."}))
            s.assertEqual(go(code,origin="https://evil.example")[0],403); s.assertEqual(go(code,host="rocketman55.net")[0],404); s.assertEqual(ask(site,join,b"x"*4000)[0],403); s.assertEqual(ask(site,join,b"[1]")[0],400); s.assertEqual(ask(site,"/api/alert",{"do":"code"})[0],404); s.assertEqual(ask(site,"/api/save",{})[0],404)
            up[-1].joined=time.time(); s.assertEqual(go(code,slow=False)[0],429)
            for where in("https://192.168.1.1/x","http://web.push.apple.com/x","https://web.push.apple.com.evil.example/x","https://web.push.apple.com@evil.example/x","https://web.push.apple.com:8080/x","https://evil.example/push.apple.com","https://web.push.apple.com/\r\nX: y",7,None): s.assertEqual(go(code,s.phone(where)[0])[0],403,where)
            s.assertEqual(go(code,{**me,"keys":{"p256dh":"AAAA","auth":"AAAA"}})[0],403); s.assertEqual(out,[])           # an alert only ever goes to a push service
            fail[:]=[urllib.error.HTTPError("https://x/SECRET1",403,"SECRET1",{},None)]; s.assertEqual(go(code)[0],403); fail.clear(); s.assertFalse(app.world.alerts.phone.on)
            s.assertEqual(go(code.lower().replace("-"," ")),(200,{})); u,b,h=out[-1]; s.assertEqual(u,me["endpoint"]); s.assertEqual((h["content-encoding"],h["ttl"],h["urgency"]),("aes128gcm","86400","high")); n=read(b); s.assertEqual(n["web_push"],8030); s.assertIn("Alerts are on",n["notification"]["body"])
            s.assertEqual(go(code)[0],403); st=ask(home,"/api/status",{},method="GET")[1]["alert"]; s.assertEqual((st["on"],st["via"]),(True,"phone")); s.assertEqual(ask(home,"/api/alert",{"do":"test"})[0],200); s.assertIn("test",read(out[-1][1])["notification"]["body"])
            s.assertEqual(ask(site,"/api/alerts",{},method="GET")[0],200)
            key=open(s.d+"/keys/push.json").read(); s.assertEqual(oct(os.stat(s.d+"/keys/push.json").st_mode)[-3:],"600"); secret=json.loads(key)["key"]
            for path in("/api/status","/api/alerts","/api/quakes","/api/site"):
                k=http.client.HTTPConnection("127.0.0.1",site); k.request("GET",path); r=k.getresponse(); s.assertEqual(r.status,200); t=__import__("gzip").decompress(r.read()).decode(); [s.assertNotIn(x,t) for x in("SECRET1",secret,"since","last",me["keys"]["auth"])]
            s.assertEqual(ask(home,"/api/alert",{"do":"remove"})[0],200); s.assertFalse(app.world.alerts.phone.on); s.assertNotIn("SECRET1",open(s.d+"/keys/push.json").read())
        for x in("SECRET1",secret,code,code.replace("-",""),me["keys"]["auth"]): s.assertNotIn(x,log.getvalue()+json.dumps(app.status()))
    def test_codes_end(s):
        import push; from unittest import mock
        c,out,_=s.pushes(); p=push.Phone(c,lambda *a:None); me,_=s.phone(); code=p.code()["code"]
        for i in range(push.TRIES): s.assertRaises(push.Denied,p.join,"wrong",me)
        s.assertRaises(push.Denied,p.join,code,me); old=p.code()["code"]; new=p.code()["code"]; s.assertRaises(push.Denied,p.join,old,me)
        with mock.patch.object(push.time,"time",lambda t=time.time():t+push.LASTS+9): s.assertRaises(push.Denied,p.join,new,me)
        p.join(new,me); key=p.book["key"]; s.assertTrue(push.Phone(c,None).on); p.code(); s.assertEqual(p.book["key"],key); s.assertTrue(p.on)      # another code changes nothing for the phone that is connected
    def test_a_refusal_says_why_without_secrets(s):
        import push, alert
        c,_,fail=s.pushes(); me,_=s.phone()
        for e,why in((urllib.error.HTTPError("x",403,"",{},None),"code 403"),(urllib.error.HTTPError("x",503,"",{},None),"code 503"),(urllib.error.URLError("x"),"could not be reached")):
            p=push.Phone(c,alert.post); code=p.code()["code"]; fail[:]=[e]
            with s.assertRaises(push.Denied) as d: p.join(code,me)
            s.assertIn(why,d.exception.why); s.assertFalse(p.on)
            for w in(code,me["endpoint"],me["keys"]["auth"]): s.assertNotIn(w,d.exception.why+str(d.exception))
        def bad(*a): raise RuntimeError("SECRET1")
        p=push.Phone(c,bad)
        with s.assertRaises(push.Denied) as d: p.join(p.code()["code"],me)
        s.assertEqual(d.exception.why,"RuntimeError")
    def test_alerts_go_one_way_and_a_lost_phone_is_reported(s):
        import alert, contextlib
        c,out,fail=s.pushes(); json.dump({"service":"ntfy","topic":"TOPICKEY"},open(c["alert_file"],"w")); a=alert.Alerts(c); me,read=s.phone(); a.phone.join(a.phone.code()["code"],me); out.clear(); a.ready(); q=lambda i:{**s.quake(time.time()+i)[0],"id":str(i),"lat":i*2.}
        with contextlib.redirect_stdout(io.StringIO()) as log:
            a.add(q(1),.001); a.flush(); s.assertEqual([o[0] for o in out],[me["endpoint"]]); n=read(out[0][1])["notification"]; s.assertIn("1 in 1,000",n["body"]); s.assertEqual(n["tag"],"1")
            for w in("km","35.","106","Vertical"): s.assertNotIn(w,n["body"])
            fail[:]=[urllib.error.HTTPError("x",503,"",{},None)]; a.add(q(2),.001); a.flush(); s.assertTrue(a.phone.on); s.assertEqual(len(a.book["waiting"]),1); fail.clear(); a.flush(); s.assertEqual(len(out),2)
            real=a.phone.post; a.phone.post=lambda *k:(_ for _ in ()).throw(alert.Gone("gone")); a.add(q(3),.001); a.flush(); s.assertEqual(out[-1][0],"https://ntfy.sh/"); s.assertEqual(a.status()["via"],"ntfy"); s.assertTrue(a.status()["lost"])      # ntfy takes over
            os.remove(c["alert_file"]); st=a.status(); s.assertFalse(st["on"]); s.assertTrue(st["lost"]); a=alert.Alerts(c); s.assertTrue(a.status()["lost"]); s.assertRaises(ValueError,a.test)
            a.phone.join(a.phone.code()["code"],me); s.assertIsNone(a.status()["lost"])
        s.assertNotIn("SECRET1",log.getvalue())
    def test_a_new_sample_rate_is_followed(s):
        r=np.random.default_rng(1)
        for old,new in((8.72,18.),(8.72,33.5),(18.,8.72)):
            c=recorder.Clock(); T=[]; out=[]; t=1.8e9
            for rate,n in((old,400),(new,1500)):
                for i in range(n): T.append(t); out+=c.add(t+abs(r.normal(0,.003)),len(T)-1); t+=1/rate
            out+=c.finish(); s.assertEqual([v for _,v,_ in out],list(range(1900))); off=[abs(a-T[v]) for a,v,_ in out]; s.assertLess(sum(x>.05 for x in off),12); s.assertLess(max(off),.8); s.assertEqual(sum(n for *_,n in out),2); s.assertAlmostEqual(c.rate,new,delta=.02)
        c=recorder.Clock(); out=[]                             # a pause of the computer, after which the waiting readings come at once
        for i in range(3000): t=1.8e9+i/8.72; h=i%500/8.72; out+=c.add(t if not 40<h<40.8 else 1.8e9+(i//500*500)/8.72+40.8,i)
        s.assertEqual(sum(n for *_,n in out),1); s.assertLess(max(abs(a-1.8e9-v/8.72) for a,v,_ in out),.12)
    def test_records_keep_the_rate_they_were_taken_at(s):
        c=cfg(s.d); x=recorder.Sensor(c["sensors"][0],recorder.Store(c)); t=T0=1.8e9; T=[]
        for rate,n in((8.72,250),(18.,900)):
            for i in range(n): T.append(t); x.keep(x.clock.add(t,len(T)-1)); t+=1/rate
            t+=8                                               # the time it takes to unplug it, change the switch and plug it in again
        x.keep(x.clock.finish()); x.flush(); t,v=x.window(T0-9,t); s.assertEqual(len(t),1150); s.assertLess(np.abs(t-np.array(T)[v.astype(int)]).max(),.01); s.assertTrue((np.diff(t)>0).all())
    def test_a_short_stop_leaves_a_short_blank(s):
        for span in (600,3600):
            t=np.arange(0,span,1/21.28); t=t[(t<span*.6)|(t>span*.6+5)]; v=np.random.default_rng(1).normal(0,20,len(t))
            r=signals.spectrogram(t,v,0,span); z=np.array(r["z"]).reshape(r["rows"],r["cols"]); blank=int((z==0).all(axis=0).sum())
            s.assertLessEqual(blank,5/span*r["cols"]+1); s.assertGreaterEqual(blank,int(5/span*r["cols"]))
    def test_a_day_with_two_rates_reads_as_one(s):
        for new in 18.,33.5:
            a,b=[np.arange(0,h*3600,1/r)+at for h,r,at in((5,8.72,0),(4,new,5*3600+40))]; t=np.r_[a,b]; q=lambda t:100*np.sin(2*np.pi*.05*t)+60*np.sin(2*np.pi*1.3*t); s.assertEqual(signals.pieces(t),[(0,len(a)),(len(a),len(t))])
            w=signals.bandpass(t,q(t),.8,3); k=((t>99)&(t<5*3600-99))|((t>5*3600+140)&(t<t[-1]-99)); s.assertLess(np.abs(w-60*np.sin(2*np.pi*1.3*t))[k].max(),6)
            u,x=signals.uniform(t,q(t)); s.assertAlmostEqual(np.median(np.diff(u[-9000:])),1/8.72,3); k=(u>5*3600+140)&(u<u[-1]-99); s.assertLess(np.abs(x-q(u))[k].max(),6); z=signals.spectrogram(t,q(t),0,9*3600+40)["z"]; z=np.array(z).reshape(-1,300) if len(z)%300==0 else np.array(z); s.assertLess((z==0).mean(),.02)
        s.assertIs(signals.uniform(a,a)[0],a)
        n=60000; r=np.random.default_rng(2)                    # the ringing is measured the same at every rate
        for rate in 18.,33.5:
            t,v,_=s.ringer(n=int(7000*rate),rate=rate); f,z=signals.ringing(t,v); s.assertAlmostEqual(f,.612,delta=.01); s.assertLess(abs(np.log(z/.026)),.4)
    def test_speed_24h(s):
        a=App(cfg(s.d),start=False); t=time.time()-86400+np.arange(751000)/8.7; fill(a,t,np.random.randint(-99,99,len(t)))
        z=time.time(); r=a.traces(t[0],t[-1],1100,"far",True); z=time.time()-z; print(f"24 h view: {z:.2f} s, {len(json.dumps(r))//1000} kB"); s.assertLess(z,2)
    def test_probe(s):
        m,sl=pty.openpty(); tty.setraw(m); tty.setraw(sl); p=subprocess.Popen([sys.executable,APP+"/probe.py",os.ttyname(sl),"3",s.d+"/raw"],stdout=subprocess.PIPE); time.sleep(.6)
        for i in range(25): os.write(m,b"%06d\r"%i); time.sleep(.02); os.write(m,b"\n"); time.sleep(.095)
        o=json.loads(p.communicate()[0]); s.assertTrue(o["ok"]); s.assertAlmostEqual(o["rate"],8.6,delta=.5)
class Space(unittest.TestCase):
    def test_space_data_keeps_the_last_good_answer_and_never_asks_too_often(s):
        import gzip, json, space
        asked=[]; ok=[True]
        def get(u):
            asked.append(u)
            if not ok[0]: raise OSError
            if "celestrak" in u: return "ISS\n1 "+"0"*67+"\n2 "+"0"*67+"\n"
            if "astronauts" in u: return json.dumps({"results":[{"name":n,"agency":{"abbrev":"A"},"type":{"name":t}} for n,t in (("Ann","Government"),("Laika","Non-Human"))]})
            if "launches" in u: return json.dumps({"results":[{"name":"R | P","net":"2027-01-01T00:00:00Z","net_precision":{"abbrev":p},"status":{"abbrev":"Go"}} for p in ("SEC","HR","M")]})
            return json.dumps({"hourly":{k:[1] for k in ("time","cloud_cover","wind_speed_10m","temperature_2m","precipitation_probability")}})
        x=space.Space(get); read=lambda: json.loads(gzip.decompress(x.body()))
        x.refresh(1e6); d=read(); s.assertEqual(len(asked),8); x.refresh(1e6+60); s.assertEqual(len(asked),8)
        s.assertEqual([p["name"] for p in d["people"]["data"]],["Ann"]); s.assertEqual([l["near"] for l in d["launches"]["data"]],["second","hour",None])
        ok[0]=False; x.refresh(2e6); s.assertEqual(read(),d); s.assertEqual(len(asked),16); x.refresh(2e6+60); s.assertEqual(len(asked),16)
        x.refresh(2e6+130); s.assertEqual(len(asked),17); s.assertIn("open-meteo",asked[-1]); x.refresh(2e6+250); s.assertEqual(len(asked),17); ok[0]=True; x.refresh(2e6+400); s.assertEqual(len(asked),18); s.assertEqual(x.due["weather"],2e6+4000)
        s.assertGreaterEqual(min(v[1] for v in space.SOURCES.values()),600)
        s.assertLess(sum(3600/v[1] for v in space.SOURCES.values() if v[0].startswith(space.LL)),12)      # it allows 15 an hour
        s.assertNotIn("past",d); s.assertEqual(set(d["launches"]["data"][0]),set(space.BRIEF)); s.assertEqual(set(json.loads(gzip.decompress(x.body("launches")))),set(space.WATCH))
    def test_launch_streams(s):
        import space
        page='<link rel="canonical" href="https://www.youtube.com/watch?v=abcdefghij1">'; s.assertEqual(space.on_air(page+'"isLiveNow":true'),"abcdefghij1"); s.assertIsNone(space.on_air(page)); s.assertIsNone(space.on_air('"isLiveNow":true'))
        v=lambda url,kind,n: {"url":url,"type":{"name":kind},"priority":n,"publisher":"P"}
        x={"name":"R | P","net":"2027-01-01T00:00:00Z","status":{"abbrev":"Go","name":"Go for Launch"},"mission":None,"pad":None,"image":{"thumbnail_url":"javascript:alert(1)"},
           "vid_urls":[v("https://www.youtube.com/watch?v=abcdefghij1","Unofficial Webcast",1),v("https://x.com/i/broadcasts/1","Official Webcast",10),v("https://youtu.be/abcdefghij2?t=5","Official Webcast",11),v("javascript:alert(1)","Official Webcast",0),v("https://evil.example/youtube.com/watch?v=abcdefghij3","Unofficial Webcast",2)]}
        d,=space.launches({"results":[x]}); s.assertEqual([y["id"] for y in d["videos"]],[None,"abcdefghij2","abcdefghij1",None]); s.assertIsNone(d["picture"]); s.assertIsNone(d["mission"])

class Pages(unittest.TestCase):
    def test_the_script_of_every_page_can_be_read(s):
        import re, shutil
        node=shutil.which("node")
        if not node: s.skipTest("needs node")
        for f in ("index.html","site.html","splash.html","launches.html"):
            for x in re.findall(r"<script[^>]*>(.*?)</script>",open(f"{APP}/web/{f}").read(),re.S):
                with tempfile.NamedTemporaryFile("w",suffix=".js") as t:
                    t.write(x); t.flush(); r=subprocess.run([node,"--check",t.name],capture_output=True,text=True); s.assertEqual(r.returncode,0,f+": "+r.stderr[:300])


if __name__=="__main__": unittest.main(verbosity=1)
