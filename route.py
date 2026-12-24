# -*- coding: utf-8 -*-
# 방문 루트 만들기 - 도로(자동차 주행) 기준 최적 순서 (카카오 API)
# 실행: python route.py   (같은 폴더에 주소목록.xlsx)
import json, math, os, random, re, sys, time
from concurrent.futures import ThreadPoolExecutor
import requests
import pandas as pd

REST_API_KEY = "5a93547835eadc7b914d980ca584ca41"
START_ADDRESS = "충남 홍성군 광천읍 홍남로 637-6"
INPUT_FILE = "주소목록.xlsx"
OUTPUT_FILE = "방문순서.xlsx"
ADDRESS_COLUMN = "주소(번지)"
HOSTED_PASSWORD = "473075"   # 인터넷 게시용 페이지의 비밀번호 (8자 이상 추천)
KAKAO_JS_KEY = "a769b1a00c80379070c2f73c56b680cf"   # 카카오맵 지도용 (REST 키와 다른 키)
OPTIMIZE_BY = "DISTANCE"        # DISTANCE: 총 주행거리 최소 / TIME: 총 소요시간 최소
RETURN_TO_START = False          # False: 마지막 집에서 끝 / True: 자재센터로 복귀
DAYS = [("1일차_광천읍", "광천읍"), ("2일차_은하면", "은하면")]
OTHER_SHEET = "3일차_기타"
WORKERS = 3

H = {"Authorization": f"KakaoAK {REST_API_KEY}"}
GEO_CACHE, MAT_CACHE = "geocode_cache.json", "matrix_cache.json"

def load(p):
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}
def save(p, d):
    json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False)

geo, mat = load(GEO_CACHE), load(MAT_CACHE)

def variants(addr):
    a = str(addr).strip()
    base = re.sub(r"\([^)]*\)", " ", a)
    base = re.sub(r"\s+", " ", base).strip()
    out, t = [a, base], base.split()
    while len(t) > 4:
        t = t[:-1]
        out.append(" ".join(t))
    seen, res = set(), []
    for v in out:
        if v and v not in seen:
            seen.add(v); res.append(v)
    return res

def geocode_one(q):
    for url in ("https://dapi.kakao.com/v2/local/search/address.json",
                "https://dapi.kakao.com/v2/local/search/keyword.json"):
        r = requests.get(url, headers=H, params={"query": q}, timeout=10)
        if r.status_code != 200:
            raise RuntimeError(f"좌표 변환 오류 {r.status_code}: {r.text[:200]}")
        docs = r.json().get("documents", [])
        if docs:
            return [float(docs[0]["x"]), float(docs[0]["y"])]
        time.sleep(0.05)
    return None

def geocode(addr):
    if addr in geo:
        return geo[addr]
    res = None
    for v in variants(addr):
        res = geocode_one(v)
        if res:
            break
    geo[addr] = res
    save(GEO_CACHE, geo)
    return res

def leg(a, b):
    key = f"{OPTIMIZE_BY}|{a[0]:.6f},{a[1]:.6f}|{b[0]:.6f},{b[1]:.6f}"
    if key in mat:
        return mat[key]
    params = {"origin": f"{a[0]},{a[1]}", "destination": f"{b[0]},{b[1]}",
              "priority": OPTIMIZE_BY, "summary": "true"}
    for attempt in range(6):
        r = requests.get("https://apis-navi.kakaomobility.com/v1/directions",
                         headers=H, params=params, timeout=20)
        if r.status_code == 200:
            rt = r.json()["routes"][0]
            val = [rt["summary"]["distance"], rt["summary"]["duration"]] if rt.get("result_code", 0) == 0 else None
            mat[key] = val
            return val
        if r.status_code in (429, 500, 502, 503):
            time.sleep(1.5 * (attempt + 1)); continue
        raise RuntimeError(f"길찾기 오류 {r.status_code}: {r.text[:300]}")
    return None

ROAD_CACHE = "road_cache.json"
road = load(ROAD_CACHE)

def road_path(a, b):
    key = f"{OPTIMIZE_BY}|{a[0]:.6f},{a[1]:.6f}|{b[0]:.6f},{b[1]:.6f}"
    if key in road:
        return road[key]
    params = {"origin": f"{a[0]},{a[1]}", "destination": f"{b[0]},{b[1]}",
              "priority": OPTIMIZE_BY, "summary": "false"}
    for attempt in range(6):
        r = requests.get("https://apis-navi.kakaomobility.com/v1/directions",
                         headers=H, params=params, timeout=20)
        if r.status_code == 200:
            rt = r.json()["routes"][0]
            pts = []
            if rt.get("result_code", 0) == 0:
                for sec in rt.get("sections", []):
                    for rd in sec.get("roads", []):
                        v = rd.get("vertexes", [])
                        pts += [[round(v[i+1], 5), round(v[i], 5)] for i in range(0, len(v) - 1, 2)]
            road[key] = pts or None
            save(ROAD_CACHE, road)
            return road[key]
        if r.status_code in (429, 500, 502, 503):
            time.sleep(1.5 * (attempt + 1)); continue
        raise RuntimeError(f"도로선 조회 오류 {r.status_code}: {r.text[:300]}")
    return None

def build_matrix(pts):
    n = len(pts)
    jobs = [(i, j) for i in range(n) for j in range(n) if i != j]
    D = [[0] * n for _ in range(n)]
    T = [[0] * n for _ in range(n)]
    def run(ij):
        i, j = ij
        return ij, leg(pts[i], pts[j])
    done = 0
    with ThreadPoolExecutor(WORKERS) as ex:
        for (i, j), v in ex.map(run, jobs):
            if v is None:
                km = hav(pts[i], pts[j]) * 1.4
                D[i][j] = int(km * 1000); T[i][j] = int(km * 1000 / 11)
                print(f"경고: 경로를 찾지 못한 구간 {i}->{j} (직선거리x1.4 로 대체)")
            else:
                D[i][j], T[i][j] = v
            done += 1
            if done % 200 == 0:
                print(f"  도로 거리 조회 {done}/{len(jobs)}"); save(MAT_CACHE, mat)
    save(MAT_CACHE, mat)
    return D, T

def hav(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[1], a[0], b[1], b[0]))
    d = math.sin((la2-la1)/2)**2 + math.cos(la1)*math.cos(la2)*math.sin((lo2-lo1)/2)**2
    return 2 * 6371.0 * math.asin(math.sqrt(d))

def path_cost(order, C, ret):
    s = sum(C[order[i]][order[i+1]] for i in range(len(order) - 1))
    if ret:
        s += C[order[-1]][order[0]]
    return s

def local_search(order, C, ret):
    n = len(order)
    best = path_cost(order, C, ret)
    improved = True
    while improved:
        improved = False
        for i in range(1, n - 1):
            for j in range(i + 1, n):
                cand = order[:i] + order[i:j+1][::-1] + order[j+1:]
                c = path_cost(cand, C, ret)
                if c < best:
                    order, best, improved = cand, c, True
        for i in range(1, n):
            for j in range(1, n):
                if i == j: continue
                cand = order[:]
                x = cand.pop(i); cand.insert(j, x)
                c = path_cost(cand, C, ret)
                if c < best:
                    order, best, improved = cand, c, True
    return order, best

def solve(C, ret, tries=60):
    n = len(C)
    if n <= 2:
        return list(range(n))
    order, left = [0], set(range(1, n))
    while left:
        nxt = min(left, key=lambda j: C[order[-1]][j])
        order.append(nxt); left.remove(nxt)
    best, bc = local_search(order, C, ret)
    rnd = random.Random(7)
    for _ in range(tries):
        mid = best[1:]
        rnd.shuffle(mid[:])
        k = rnd.randint(2, max(2, len(mid) // 3))
        i = rnd.randint(0, len(mid) - k)
        seg = mid[i:i+k]; rnd.shuffle(seg)
        cand = [0] + mid[:i] + seg + mid[i+k:]
        cand, c = local_search(cand, C, ret)
        if c < bc:
            best, bc = cand, c
    return best

def plan_day(rows, start_pt):
    uniq, owners, pts = {}, [], [start_pt]
    for r in rows:
        key = re.sub(r"\s+", " ", r[1]).strip()
        if key not in uniq:
            p = geocode(r[1])
            if p is None:
                print("좌표를 못 찾은 주소(제외):", r[0], r[1]); continue
            uniq[key] = len(owners) + 1
            owners.append([]); pts.append(p)
        owners[uniq[key] - 1].append(r)
    print(f"  방문 지점 {len(pts)-1}곳 (같은 주소 합침), 도로 거리 조회 {len(pts)*(len(pts)-1)}회")
    D, T = build_matrix(pts)
    C = D if OPTIMIZE_BY == "DISTANCE" else T
    order = solve(C, RETURN_TO_START)
    seq = order + ([order[0]] if RETURN_TO_START else [])
    out, cd, ct, n, marks = [], 0, 0, 0, []
    for k, idx in enumerate(seq):
        dist = dur = 0
        if k > 0:
            dist, dur = D[seq[k-1]][idx], T[seq[k-1]][idx]
            cd += dist; ct += dur
        if idx == 0:
            out.append({"순서": 0 if k == 0 else "", "마을": "", "이름": "자재센터", "주소": START_ADDRESS, "전화번호": "",
                        "구간거리(km)": round(dist/1000, 1), "구간시간(분)": round(dur/60),
                        "누적거리(km)": round(cd/1000, 1), "누적시간(분)": round(ct/60)}); continue
        first = True
        rp = road_path(pts[seq[k-1]], pts[idx]) if k > 0 else None
        print(f"  도로선 {len(marks)+1}/{len(seq)-1}", end="\r")
        marks.append({"n": n + 1, "path": rp, "lon": pts[idx][0], "lat": pts[idx][1],
                      "people": [{"name": r[0], "village": r[3], "phone": r[2], "addr": r[1]} for r in owners[idx-1]],
                      "cum_km": round(cd/1000, 1)})
        for r in owners[idx-1]:
            n += 1
            out.append({"순서": n, "마을": r[3], "이름": r[0], "주소": r[1], "전화번호": r[2],
                        "구간거리(km)": round(dist/1000, 1) if first else 0,
                        "구간시간(분)": round(dur/60) if first else 0,
                        "누적거리(km)": round(cd/1000, 1), "누적시간(분)": round(ct/60)})
            first = False
    return out, cd, ct, marks

MAP_HTML = r"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>방문 루트 지도</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<style>html,body,#map{height:100%;margin:0}.pin{color:#fff;border-radius:50%;width:26px;height:26px;line-height:26px;text-align:center;font:bold 12px sans-serif;border:2px solid #fff;box-shadow:0 0 3px #000}.info{background:#fff;padding:6px 10px;border-radius:6px;font:13px sans-serif}</style></head>
<body><div id="map"></div><script>
var DATA=__DATA__, START=__START__;
var map=L.map("map");
L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",{maxZoom:19,attribution:"&copy; OpenStreetMap"}).addTo(map);
var colors=["#e63946","#1d6fd8","#2a9d3f","#f08c00","#7b2cbf"], layers={}, all=[];
L.marker([START.lat,START.lon],{icon:L.divIcon({className:"",html:'<div class="pin" style="background:#000;width:34px;height:34px;line-height:34px">출발</div>',iconSize:[34,34]})}).addTo(map).bindPopup("<b>자재센터(출발)</b><br>"+START.addr);
all.push([START.lat,START.lon]);
DATA.forEach(function(d,i){var c=colors[i%colors.length], g=L.layerGroup(), line=[[START.lat,START.lon]];
 d.marks.forEach(function(m){line.push([m.lat,m.lon]);all.push([m.lat,m.lon]);
  var html=m.people.map(function(p){return "<b>"+p.name+"</b> ("+p.village+")<br>"+p.phone+"<br>"+p.addr}).join("<hr>");
  L.marker([m.lat,m.lon],{icon:L.divIcon({className:"",html:'<div class="pin" style="background:'+c+'">'+m.n+'</div>',iconSize:[26,26]})}).bindPopup("<b>"+d.day+" "+m.n+"번째</b> (누적 "+m.cum_km+"km)<hr>"+html).addTo(g);});
 L.polyline(line,{color:c,weight:3,opacity:.8,dashArray:"6 6"}).addTo(g);
 g.addTo(map); layers[d.day+" ("+d.total_km+"km)"]=g;});
L.control.layers(null,layers,{collapsed:false}).addTo(map);
map.fitBounds(all,{padding:[30,30]});
</script></body></html>"""

def make_map(results, start, path="지도.html"):
    data = [{"day": d, "total_km": round(cd/1000, 1), "marks": mk} for d, cd, mk in results]
    html = MAP_HTML.replace("__DATA__", json.dumps(data, ensure_ascii=False))
    html = html.replace("__START__", json.dumps({"lon": start[0], "lat": start[1], "addr": START_ADDRESS}, ensure_ascii=False))
    open(path, "w", encoding="utf-8").write(html)

KAKAO_HTML = r"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><title>방문 루트 - 카카오맵</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>html,body{height:100%;margin:0;font-family:sans-serif}#map{width:100%;height:100%}
#ctl{position:absolute;top:10px;right:10px;z-index:10;background:#fff;padding:8px 12px;border-radius:8px;box-shadow:0 1px 5px #0006;font-size:14px}
.pin{position:relative;color:#fff;border-radius:50%;width:26px;height:26px;line-height:26px;text-align:center;font:bold 12px sans-serif;border:2px solid #fff;box-shadow:0 0 3px #000;cursor:pointer}
.lbl{position:absolute;left:30px;top:4px;white-space:nowrap;font:11px/14px sans-serif;color:#222;background:rgba(255,255,255,.88);padding:0 3px;border-radius:3px;pointer-events:none}
.iw{padding:8px 10px;font-size:13px;min-width:200px}</style>
<script src="https://dapi.kakao.com/v2/maps/sdk.js?appkey=__KEY__"></script></head>
<body><div id="map"></div><div id="ctl"></div><script>
var DATA=__DATA__, START=__START__;
var map=new kakao.maps.Map(document.getElementById("map"),{center:new kakao.maps.LatLng(START.lat,START.lon),level:8});
var bounds=new kakao.maps.LatLngBounds(), colors=["#e63946","#1d6fd8","#2a9d3f","#f08c00","#7b2cbf"], iw=null, groups=[];
function ll(lat,lon){var p=new kakao.maps.LatLng(lat,lon);bounds.extend(p);return p;}
function pin(pos,txt,color,size,label){var el=document.createElement("div");el.className="pin";el.style.background=color;
 if(size){el.style.width=el.style.height=el.style.lineHeight=size+"px";}el.textContent=txt;
 if(label){var sp2=document.createElement("span");sp2.className="lbl";sp2.textContent=label;el.appendChild(sp2);}
 var o=new kakao.maps.CustomOverlay({position:pos,content:el,yAnchor:0.5,xAnchor:0.5});return {o:o,el:el};}
function popup(pos,html){if(iw)iw.close();iw=new kakao.maps.InfoWindow({position:pos,content:"<div class=iw>"+html+"</div>",removable:true});iw.open(map);}
var sp=ll(START.lat,START.lon), s=pin(sp,"출발","#000",34); s.o.setMap(map);
s.el.onclick=function(){popup(sp,"<b>자재센터(출발)</b><br>"+START.addr);};
var ctl=document.getElementById("ctl");
DATA.forEach(function(d,i){var c=colors[i%colors.length], items=[], path=[sp], prev=[START.lat,START.lon];
 d.marks.forEach(function(m){var p=ll(m.lat,m.lon);var seg=(m.path&&m.path.length>1)?m.path:[prev,[m.lat,m.lon]];seg.forEach(function(q){path.push(new kakao.maps.LatLng(q[0],q[1]));});prev=[m.lat,m.lon];
  var k=pin(p,m.n,c,null,m.people.map(function(q){return q.name}).join("·"));k.o.setMap(map);items.push(k.o);
  k.el.onclick=function(){popup(p,"<b>"+d.day+" "+m.n+"번째</b> (누적 "+m.cum_km+"km)<hr>"+m.people.map(function(q){return "<b>"+q.name+"</b> ("+q.village+")<br>"+q.phone+"<br>"+q.addr}).join("<hr>"));};});
 var line=new kakao.maps.Polyline({map:map,path:path,strokeWeight:4,strokeColor:c,strokeOpacity:0.8,strokeStyle:"solid"});items.push(line);
 var lb=document.createElement("label");lb.style.display="block";lb.innerHTML='<input type="checkbox" checked> <span style="color:'+c+'">●</span> '+d.day+" ("+d.total_km+"km)";
 lb.firstChild.onchange=function(e){items.forEach(function(it){it.setMap(e.target.checked?map:null);});};ctl.appendChild(lb);});
map.setBounds(bounds);
</script></body></html>"""

def make_kakao_map(results, start, path="지도_카카오.html"):
    data = [{"day": d, "total_km": round(cd/1000, 1), "marks": mk} for d, cd, mk in results]
    html = KAKAO_HTML.replace("__KEY__", KAKAO_JS_KEY).replace("__DATA__", json.dumps(data, ensure_ascii=False))
    html = html.replace("__START__", json.dumps({"lon": start[0], "lat": start[1], "addr": START_ADDRESS}, ensure_ascii=False))
    open(path, "w", encoding="utf-8").write(html)

def serve():
    import http.server, socketserver, threading, webbrowser
    class Q(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", 8080), Q) as httpd:
        url = "http://localhost:8080/지도_카카오.html"
        print("카카오맵 지도:", url, "\n(끝내려면 이 창에서 Ctrl+C)")
        threading.Timer(1, lambda: webbrowser.open(url)).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass

PHONE_MAP_JS = r"""<script>
var DATA=__DATA__, START=__START__, colors=["#e63946","#1d6fd8","#2a9d3f","#f08c00","#7b2cbf"];
(function(){
if(typeof L==="undefined"){document.getElementById("map").innerHTML="<p style='padding:20px'>지도를 불러오려면 인터넷 연결이 필요합니다.</p>";return;}
var map=L.map("map");L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",{maxZoom:19,attribution:"&copy; OpenStreetMap"}).addTo(map);
L.marker([START.lat,START.lon],{icon:L.divIcon({className:"",html:'<div class="pin" style="background:#000;width:32px;height:32px;line-height:32px">출발</div>',iconSize:[32,32]})}).addTo(map).bindPopup("자재센터(출발)");
var groups=[],tabs=document.getElementById("tabs");
DATA.forEach(function(d,i){var c=colors[i%colors.length],g=L.featureGroup(),line=[[START.lat,START.lon]],prev=[START.lat,START.lon];
 d.marks.forEach(function(m){var seg=(m.path&&m.path.length>1)?m.path:[prev,[m.lat,m.lon]];line=line.concat(seg);prev=[m.lat,m.lon];
  var nm=m.people.map(function(p){return p.name}).join("·");
  L.marker([m.lat,m.lon],{icon:L.divIcon({className:"",html:'<div class="pin" style="background:'+c+'">'+m.n+'<span class="lbl">'+nm+'</span></div>',iconSize:[24,24],iconAnchor:[12,12]})})
   .bindPopup('<div class="pop"><b>'+d.day+" "+m.n+"번째</b><br>"+nm+'<br><a href="#d'+i+'n'+m.n+'">목록에서 보기</a></div>').addTo(g);});
 L.polyline(line,{color:c,weight:4,opacity:.85}).addTo(g);groups.push(g);
 var b=document.createElement("button");b.textContent=d.day.replace(/^\d+일차_?/,function(x){return x.replace("_"," ")})+" ("+d.total_km+"km)";b.onclick=function(){show(i)};tabs.appendChild(b);});
var all=document.createElement("button");all.textContent="전체";all.onclick=function(){show(-1)};tabs.insertBefore(all,tabs.firstChild);
function show(k){groups.forEach(function(g,i){if(k<0||k===i)g.addTo(map);else map.removeLayer(g);});
 var fg=L.featureGroup(k<0?groups:[groups[k]]);map.fitBounds(fg.getBounds(),{padding:[25,25]});
 Array.prototype.forEach.call(tabs.children,function(el,j){el.className=(j===k+1)?"on":"";});}
show(-1);
})();
</script>"""

def make_phone_page(results, start, path="방문목록_폰용.html"):
    import html as H_, urllib.parse as up
    def q(n): return up.quote(str(n).replace(",", " ").replace("/", " "), safe="")
    def lab(a): return re.sub(r"\s+", " ", re.sub(r"\([^)]*\)", " ", str(a))).strip()
    e = H_.escape
    parts = ["""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>방문 목록</title><link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"/><script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script><style>#map{height:52vh;margin:0 8px;border-radius:10px}#tabs{margin:8px;display:flex;gap:6px;flex-wrap:wrap}#tabs button{padding:9px 13px;border:0;border-radius:8px;background:#e5e7eb;font-size:14px}#tabs button.on{background:#222;color:#fff}.pin{color:#fff;border-radius:50%;width:24px;height:24px;line-height:24px;text-align:center;font:bold 11px sans-serif;border:2px solid #fff;box-shadow:0 0 3px #000;position:relative}.lbl{position:absolute;left:26px;top:3px;white-space:nowrap;font:11px/14px sans-serif;color:#222;background:rgba(255,255,255,.88);padding:0 3px;border-radius:3px}.pop a{color:#1d6fd8}body{font-family:sans-serif;margin:0;background:#f3f4f6;font-size:16px}h2{margin:0;padding:12px;background:#222;color:#fff;position:sticky;top:0;z-index:5}
.card{background:#fff;margin:8px;padding:10px 12px;border-radius:10px;box-shadow:0 1px 3px #0003}.done{opacity:.45}.top{display:flex;align-items:center;gap:8px}
.no{background:#1d6fd8;color:#fff;border-radius:50%;min-width:30px;height:30px;line-height:30px;text-align:center;font-weight:bold}.km{color:#666;font-size:13px;margin-left:auto}
.p{margin:6px 0 2px}.a{color:#555;font-size:14px}.b{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.b a{padding:8px 10px;border-radius:8px;background:#fee500;color:#000;text-decoration:none;font-size:14px}.b a.t{background:#e5e7eb}label{margin-left:6px}</style></head><body><div id="tabs"></div><div id="map"></div>"""]
    for di, (day, cd, marks) in enumerate(results):
        parts.append(f"<h2>{e(day)} · 총 {cd/1000:.1f}km · {len(marks)}곳</h2>")
        prev = (lab(START_ADDRESS), start[1], start[0])
        for m in marks:
            names = "·".join(p["name"] for p in m["people"])
            nm = f'{m["n"]}.{names}'
            cur = (lab(m["people"][0]["addr"]), m["lat"], m["lon"])
            to = f"https://map.kakao.com/link/to/{q(cur[0])},{cur[1]},{cur[2]}"
            by = f"https://map.kakao.com/link/by/car/{q(prev[0])},{prev[1]},{prev[2]}/{q(cur[0])},{cur[1]},{cur[2]}"
            ft = f"https://map.kakao.com/link/from/{q(prev[0])},{prev[1]},{prev[2]}/to/{q(cur[0])},{cur[1]},{cur[2]}"
            mp = f"https://map.kakao.com/link/map/{q(cur[0])},{cur[1]},{cur[2]}"
            cid = f"d{di}n{m['n']}"
            parts.append(f'<div class="card" id="{cid}"><div class="top"><span class="no">{m["n"]}</span><b>{e(names)}</b>'
                         f'<span class="km">누적 {m["cum_km"]}km</span><label><input type="checkbox" onchange="chk(\'{cid}\',this)"> 완료</label></div>')
            for p in m["people"]:
                tel = re.sub(r"[^0-9+]", "", str(p["phone"]))
                parts.append(f'<div class="p">{e(p["name"])} ({e(p["village"])}) <a href="tel:{tel}">{e(str(p["phone"]))}</a></div>')
            parts.append(f'<div class="a">{e(m["people"][0]["addr"])}</div>')
            parts.append(f'<div class="b"><a href="{to}">여기로 길찾기(내 위치에서)</a><a href="{by}">이전 지점에서 길찾기</a><a href="{ft}">이전 지점(방법2)</a><a class="t" href="{mp}">지도로 보기</a></div></div>')
            prev = cur
    data = [{"day": d, "total_km": round(cd/1000, 1), "marks": mk} for d, cd, mk in results]
    tj = PHONE_MAP_JS.replace("__DATA__", json.dumps(data, ensure_ascii=False)).replace("__START__", json.dumps({"lon": start[0], "lat": start[1]}))
    parts.append(tj)
    parts.append("""<script>function chk(id,el){document.getElementById(id).classList.toggle("done",el.checked);localStorage.setItem(id,el.checked?"1":"");}
document.querySelectorAll(".card").forEach(function(c){if(localStorage.getItem(c.id)){c.classList.add("done");c.querySelector("input").checked=true;}});</script></body></html>""")
    open(path, "w", encoding="utf-8").write("\n".join(parts))

HOSTED_HTML = r"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>방문 루트</title>
<style>body{font-family:sans-serif;margin:0;background:#f3f4f6;font-size:16px}#lock{padding:40px 20px;text-align:center}#lock input{font-size:18px;padding:8px;width:70%}#lock button{font-size:18px;padding:8px 14px}
#tabs{margin:8px;display:flex;gap:6px;flex-wrap:wrap}#tabs button{padding:9px 13px;border:0;border-radius:8px;background:#e5e7eb;font-size:14px}#tabs button.on{background:#222;color:#fff}
#map{width:auto;height:52vh;margin:0 8px;border-radius:10px}
.pin{position:relative;color:#fff;border-radius:50%;width:24px;height:24px;line-height:24px;text-align:center;font:bold 11px sans-serif;border:2px solid #fff;box-shadow:0 0 3px #000;cursor:pointer}
.lbl{position:absolute;left:26px;top:3px;white-space:nowrap;font:11px/14px sans-serif;color:#222;background:rgba(255,255,255,.88);padding:0 3px;border-radius:3px;pointer-events:none}
.iw{padding:8px 10px;font-size:13px;min-width:160px}h2{margin:10px 0 0;padding:12px;background:#222;color:#fff}
.card{background:#fff;margin:8px;padding:10px 12px;border-radius:10px;box-shadow:0 1px 3px #0003}.done{opacity:.45}.top{display:flex;align-items:center;gap:8px}
.no{background:#1d6fd8;color:#fff;border-radius:50%;min-width:30px;height:30px;line-height:30px;text-align:center;font-weight:bold}.km{color:#666;font-size:13px;margin-left:auto}
.p{margin:6px 0 2px}.a{color:#555;font-size:14px}.b{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.b a{padding:8px 10px;border-radius:8px;background:#fee500;color:#000;text-decoration:none;font-size:14px}.b a.t{background:#e5e7eb}label{margin-left:6px}.next{margin:8px;padding:12px;border-radius:12px;background:#fff8d6;border:2px solid #ffd400;box-shadow:0 1px 4px #0003}.next .nh{font-size:13px;color:#7a6200;margin-bottom:6px}.next .nm{font-size:20px;font-weight:bold;display:flex;align-items:center;gap:8px}.sep{margin:14px 12px 4px;color:#666;font-size:14px;font-weight:bold}.mv{padding:8px 10px;border:0;border-radius:8px;background:#e5e7eb;font-size:14px}.dn{padding:8px 10px;border:0;border-radius:8px;background:#2a9d3f;color:#fff;font-size:14px}.sm{font-size:12px;padding:4px 8px;margin-left:8px;border:0;border-radius:6px;background:#555;color:#fff}#foot{text-align:center;margin:20px}.navbox{margin:8px;padding:12px;border-radius:12px;background:#e8f4ff;border:2px solid #00a2ff}.ng{font-size:20px;font-weight:bold}.ns{font-size:13px;color:#456;margin-top:4px}.nb{margin-top:8px;display:flex;gap:6px;flex-wrap:wrap}.ne{color:#b00020;font-size:14px}</style>
<script src="https://dapi.kakao.com/v2/maps/sdk.js?appkey=__KEY__"></script></head><body>
<div id="lock"><form id="f"><p><b>비밀번호를 입력하세요</b></p><input id="pw" type="password" autocomplete="current-password"> <button>열기</button><p id="err" style="color:#c00"></p></form></div>
<div id="app" style="display:none"><div id="tabs"></div><div id="map"></div><div id="rstbox"></div><div id="navbox"></div><div id="next"></div><div id="list"></div><div id="foot"><button class="mv" data-act="resetall">완료·순서 모두 초기화</button></div></div>
<script>
var ENC=__ENC__;
function b64(s){return Uint8Array.from(atob(s),function(c){return c.charCodeAt(0)});}
async function dec(pw){var km=await crypto.subtle.importKey("raw",new TextEncoder().encode(pw),"PBKDF2",false,["deriveKey"]);
 var key=await crypto.subtle.deriveKey({name:"PBKDF2",salt:b64(ENC.salt),iterations:ENC.it,hash:"SHA-256"},km,{name:"AES-GCM",length:256},false,["decrypt"]);
 var pt=await crypto.subtle.decrypt({name:"AES-GCM",iv:b64(ENC.iv)},key,b64(ENC.ct));return JSON.parse(new TextDecoder().decode(pt));}
function esc(t){return String(t).replace(/[&<>"]/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]});}
function lab(a){return String(a).replace(/\([^)]*\)/g," ").replace(/\s+/g," ").trim();}
function q(n){return encodeURIComponent(String(n).replace(/[,\/]/g," "));}
function render(D){
 document.getElementById("lock").style.display="none";document.getElementById("app").style.display="block";
 var colors=["#e63946","#1d6fd8","#2a9d3f","#f08c00","#7b2cbf"],GRAY="#9e9e9e",S=D.start,sp=new kakao.maps.LatLng(S.lat,S.lon),iw=null;
 var map=new kakao.maps.Map(document.getElementById("map"),{center:sp,level:8});
 var ST;try{ST=JSON.parse(localStorage.getItem("state2"))||{};}catch(e){ST={};}
 ST.done=ST.done||{};ST.ord=ST.ord||{};
 function save(){localStorage.setItem("state2",JSON.stringify(ST));}
 function popup(pos,h){if(iw)iw.close();iw=new kakao.maps.InfoWindow({position:pos,content:"<div class=iw>"+h+"</div>",removable:true});iw.open(map);}
 function mkpin(pos,txt,color,label,size){var el=document.createElement("div");el.className="pin";el.style.background=color;
  if(size){el.style.width=el.style.height=el.style.lineHeight=size+"px";}
  var tn=document.createTextNode(txt);el.appendChild(tn);
  if(label){var s2=document.createElement("span");s2.className="lbl";s2.textContent=label;el.appendChild(s2);}
  return {el:el,tn:tn,o:new kakao.maps.CustomOverlay({position:pos,content:el,xAnchor:0.5,yAnchor:0.5})};}
 var st=mkpin(sp,"출발","#000",null,34);st.o.setMap(map);st.el.onclick=function(){popup(sp,"<b>자재센터(출발)</b>");};
 var days=[],tabs=document.getElementById("tabs"),listEl=document.getElementById("list"),nextEl=document.getElementById("next"),view=-1;
 var REST=D.rest||"",nav={on:false,tid:null,route:null,lastFetch:0,fetching:false,spoken:{},voice:true,line:null,wl:null,err:"",fitted:false},cur=null,navEl=document.getElementById("navbox");
 function hav(a,b,c,d){var R=6371000,r=Math.PI/180,x=(c-a)*r,y=(d-b)*r,h=Math.sin(x/2)*Math.sin(x/2)+Math.cos(a*r)*Math.cos(c*r)*Math.sin(y/2)*Math.sin(y/2);return 2*R*Math.asin(Math.sqrt(h));}
 function nearIdx(path,lat,lon){var bi=0,bd=1e18;for(var k=0;k<path.length;k++){var dy=path[k][0]-lat,dx=(path[k][1]-lon)*0.8,dd=dy*dy+dx*dx;if(dd<bd){bd=dd;bi=k;}}return bi;}
 function curDayIdx(){var bi=view;if(bi<0){bi=0;for(var k=0;k<days.length;k++){if(days[k].nextId){bi=k;break;}}}return bi;}

 D.days.forEach(function(d,i){
  var c=colors[i%colors.length],prev=[S.lat,S.lon],dp=[sp];
  d.c=c;d.byId={};d.def=[];d.items=[];d.b=new kakao.maps.LatLngBounds();d.b.extend(sp);
  d.marks.forEach(function(m){
   m.id="d"+i+"n"+m.n;d.byId[m.id]=m;d.def.push(m.id);
   m.pos=new kakao.maps.LatLng(m.lat,m.lon);d.b.extend(m.pos);
   var seg=(m.path&&m.path.length>1)?m.path:[prev,[m.lat,m.lon]];seg.forEach(function(x){dp.push(new kakao.maps.LatLng(x[0],x[1]));});prev=[m.lat,m.lon];
   m.nm=m.people.map(function(x){return x.name}).join("·");
   m.k=mkpin(m.pos,m.n,c,m.nm);m.k.o.setMap(map);d.items.push(m.k.o);
   m.k.el.onclick=function(){popup(m.pos,"<b>"+esc(d.day)+"</b><br>"+esc(m.nm)+'<br><a href="#'+m.id+'">목록에서 보기</a>');};
  });
  d.defPath=dp;d.line=new kakao.maps.Polyline({map:map,path:dp,strokeWeight:4,strokeColor:c,strokeOpacity:0.85,strokeStyle:"solid"});d.items.push(d.line);
  d.sec=document.createElement("div");listEl.appendChild(d.sec);days.push(d);
  var bt=document.createElement("button");bt.textContent=d.day.replace("_"," ")+" ("+d.total_km+"km)";bt.onclick=function(){show(i)};tabs.appendChild(bt);
 });
 var all=document.createElement("button");all.textContent="전체";all.onclick=function(){show(-1)};tabs.insertBefore(all,tabs.firstChild);
 function getOrd(i){var d=days[i],o=ST.ord[i];if(o&&o.length===d.def.length&&o.every(function(x){return d.byId[x]}))return o;return d.def;}
 function isDef(i){return getOrd(i)===days[i].def;}
 function links(i,idx,ord){var d=days[i],m=d.byId[ord[idx]],pm=idx>0?d.byId[ord[idx-1]]:null;
  var pl=pm?[lab(pm.people[0].addr),pm.lat,pm.lon]:[lab(S.addr),S.lat,S.lon],cur=[lab(m.people[0].addr),m.lat,m.lon];
  var P=function(a){return q(a[0])+","+a[1]+","+a[2]};
  return {to:"https://map.kakao.com/link/to/"+P(cur),by:"https://map.kakao.com/link/by/car/"+P(pl)+"/"+P(cur),ft:"https://map.kakao.com/link/from/"+P(pl)+"/to/"+P(cur),mp:"https://map.kakao.com/link/map/"+P(cur)};}
 function phones(m){return m.people.map(function(x){return '<div class="p">'+esc(x.name)+" ("+esc(x.village)+') <a href="tel:'+String(x.phone).replace(/[^0-9+]/g,"")+'">'+esc(x.phone)+"</a></div>";}).join("");}
 function cardHtml(i,idx,ord){var d=days[i],id=ord[idx],m=d.byId[id],isD=!!ST.done[id],L=links(i,idx,ord);
  return '<div class="card'+(isD?" done":"")+'" id="'+id+'"><div class="top"><span class="no" style="background:'+(isD?GRAY:d.c)+'">'+(idx+1)+"</span><b>"+esc(m.nm)+"</b>"+(isDef(i)?'<span class="km">누적 '+m.cum_km+"km</span>":"")+
   '<label><input type="checkbox" data-act="done" data-i="'+i+'" data-id="'+id+'"'+(isD?" checked":"")+"> 완료</label></div>"+phones(m)+'<div class="a">'+esc(m.people[0].addr)+"</div>"+
   '<div class="b"><a href="'+L.to+'">여기로 길찾기(내 위치에서)</a><a href="'+L.by+'">이전 지점에서 길찾기</a><a href="'+L.ft+'">이전 지점(방법2)</a><a class="t" href="'+L.mp+'">지도로 보기</a>'+
   '<button class="mv" data-act="focus" data-i="'+i+'" data-id="'+id+'">지도에서 위치</button>'+(isD?"":'<button class="mv" data-act="up" data-i="'+i+'" data-id="'+id+'">▲ 위로</button><button class="mv" data-act="down" data-i="'+i+'" data-id="'+id+'">▼ 아래로</button>')+"</div></div>";}
 function refresh(){
  days.forEach(function(d,i){
   var ord=getOrd(i),pend=ord.filter(function(x){return !ST.done[x]}),dn=ord.filter(function(x){return ST.done[x]}).sort(function(a,b){return ST.done[a]-ST.done[b]});
   d.nextId=pend[0]||null;d.left=pend.length;
   ord.forEach(function(id,idx){var m=d.byId[id],isD=!!ST.done[id],isN=(id===d.nextId);
    m.k.tn.nodeValue=idx+1;m.k.el.style.background=isD?GRAY:d.c;m.k.el.style.boxShadow=isN?"0 0 0 4px #ffd400,0 0 6px #000":"0 0 3px #000";m.k.o.setZIndex(isN?5:1);});
   d.line.setPath(isDef(i)?d.defPath:[sp].concat(ord.map(function(id){return d.byId[id].pos})));
   try{d.line.setOptions({strokeStyle:isDef(i)?"solid":"shortdash"});}catch(e){}
   var h="<h2>"+esc(d.day)+" · "+(ord.length-pend.length)+"/"+ord.length+" 완료 · 총 "+d.total_km+"km"+(isDef(i)?"":' · 순서 변경됨(선은 직선) <button class="sm" data-act="resetord" data-i="'+i+'">원래 순서</button>')+"</h2>";
   pend.forEach(function(id){h+=cardHtml(i,ord.indexOf(id),ord);});
   if(dn.length){h+='<div class="sep">✔ 완료 '+dn.length+"곳</div>";dn.forEach(function(id){h+=cardHtml(i,ord.indexOf(id),ord);});}
   d.sec.innerHTML=h;
  });
  var bi=curDayIdx();
  var d=days[bi],nh="";
  if(d&&d.nextId){var ord=getOrd(bi),idx=ord.indexOf(d.nextId),m=d.byId[d.nextId],L=links(bi,idx,ord);
   nh='<div class="next"><div class="nh">▶ 다음 방문지 · '+esc(d.day)+" (남은 "+d.left+"곳)</div><div class=\"nm\"><span class=\"no\" style=\"background:"+d.c+'">'+(idx+1)+"</span>"+esc(m.nm)+"</div>"+phones(m)+'<div class="a">'+esc(m.people[0].addr)+"</div>"+
    '<div class="b"><a href="'+L.to+'">길찾기(내 위치에서)</a><a href="'+L.by+'">이전 지점에서</a><button class="mv" data-act="focus" data-i="'+bi+'" data-id="'+d.nextId+'">지도에서 위치</button><button class="mv" data-act="navstart">🧭 앱 안에서 안내</button><button class="dn" data-act="bdone" data-id="'+d.nextId+'">✔ 방문 완료</button></div></div>';
  }else if(d){nh='<div class="next"><div class="nh">'+esc(d.day)+" 모든 방문을 마쳤습니다 🎉</div></div>";}
  nextEl.innerHTML=nh;navUpdate();
 }
 function show(k){view=k;document.getElementById("rstbox").innerHTML="";var b=new kakao.maps.LatLngBounds();b.extend(sp);
  days.forEach(function(d,i){var on=(k<0||k===i);d.items.forEach(function(it){it.setMap(on?map:null)});d.sec.style.display=on?"block":"none";if(on){b.extend(d.b.getSouthWest());b.extend(d.b.getNorthEast());}});
  map.setBounds(b);Array.prototype.forEach.call(tabs.children,function(el,j){if(j<=days.length)el.className=(j===k+1)?"on":"";});refresh();}
 function move(i,id,dir){var o=getOrd(i).slice(),p=[];o.forEach(function(x,k){if(!ST.done[x])p.push(k)});
  var pos=p.indexOf(o.indexOf(id)),tg=pos+dir;if(pos<0||tg<0||tg>=p.length)return;var a=p[pos],b=p[tg],t=o[a];o[a]=o[b];o[b]=t;ST.ord[i]=o;save();refresh();}
 function focus(i,id){var m=days[i].byId[id];map.setCenter(m.pos);map.setLevel(4);popup(m.pos,"<b>"+esc(m.nm)+"</b>");window.scrollTo(0,0);}
 function speak(t){if(!nav.voice||!window.speechSynthesis)return;try{var u=new SpeechSynthesisUtterance(t);u.lang="ko-KR";window.speechSynthesis.cancel();window.speechSynthesis.speak(u);}catch(e){}}
 function navShow(h){navEl.innerHTML='<div class="navbox">'+h+'<div class="nb"><button class="mv" data-act="navvoice">🔊 음성 '+(nav.voice?"끄기":"켜기")+'</button><button class="mv" data-act="navstop">안내 종료</button></div></div>';}
 function navStart(){if(!REST){alert("이 페이지에는 길찾기용 키가 들어 있지 않습니다. route.py를 다시 실행해 올려 주세요.");return;}
  nav.on=true;nav.tid=null;nav.err="";if(!startWatch()){nav.on=false;return;}
  try{if(navigator.wakeLock)navigator.wakeLock.request("screen").then(function(l){nav.wl=l;}).catch(function(){});}catch(e){}
  speak("안내를 시작합니다");navUpdate();}
 function navStop(){nav.on=false;nav.route=null;if(nav.line){nav.line.setMap(null);nav.line=null;}try{if(nav.wl){nav.wl.release();nav.wl=null;}}catch(e){}navEl.innerHTML="";if(window.speechSynthesis)window.speechSynthesis.cancel();}
 function navFetch(m){nav.fetching=true;nav.lastFetch=Date.now();var tid=m.id;
  var u="https://apis-navi.kakaomobility.com/v1/directions?origin="+cur.lon+","+cur.lat+"&destination="+m.lon+","+m.lat+"&priority=RECOMMEND&summary=false";
  fetch(u,{headers:{Authorization:"KakaoAK "+REST}}).then(function(r){if(!r.ok)throw new Error("HTTP "+r.status);return r.json();}).then(function(j){
   nav.fetching=false;if(!nav.on||nav.tid!==tid)return;
   var rt=j.routes&&j.routes[0];if(!rt||rt.result_code!==0)throw new Error((rt&&rt.result_msg)||"경로 없음");
   var path=[];rt.sections.forEach(function(sc){(sc.roads||[]).forEach(function(rd){var v=rd.vertexes;for(var k=0;k+1<v.length;k+=2)path.push([v[k+1],v[k]]);});});
   if(path.length<2)throw new Error("경로 좌표 없음");
   var cum=[0];for(var k=1;k<path.length;k++)cum[k]=cum[k-1]+hav(path[k-1][0],path[k-1][1],path[k][0],path[k][1]);
   var gs=[];rt.sections.forEach(function(sc){(sc.guides||[]).forEach(function(g){gs.push({n:g.name||"",t:g.guidance||"",i:nearIdx(path,g.y,g.x)});});});
   nav.route={path:path,cum:cum,total:cum[cum.length-1]||1,dur:rt.summary.duration,guides:gs};nav.err="";
   if(nav.line)nav.line.setMap(null);
   nav.line=new kakao.maps.Polyline({map:map,path:path.map(function(p){return new kakao.maps.LatLng(p[0],p[1]);}),strokeWeight:7,strokeColor:"#00a2ff",strokeOpacity:0.9});
   if(!nav.fitted){var b=new kakao.maps.LatLngBounds();b.extend(new kakao.maps.LatLng(cur.lat,cur.lon));b.extend(new kakao.maps.LatLng(m.lat,m.lon));map.setBounds(b);nav.fitted=true;}
   navUpdate();
  }).catch(function(e){nav.fetching=false;nav.err=String(e.message||e);navUpdate();});}
 function navUpdate(){
  if(!nav.on)return;
  var d=days[curDayIdx()],tid=d&&d.nextId;
  if(!tid){navShow('<div class="ng">모든 방문을 마쳤습니다 🎉</div>');return;}
  if(nav.tid!==tid){nav.tid=tid;nav.route=null;nav.lastFetch=0;nav.spoken={};nav.fitted=false;nav.err="";if(nav.line){nav.line.setMap(null);nav.line=null;}}
  var m=d.byId[tid],title='<div class="ns">목적지: '+esc(m.nm)+"</div>";
  if(!cur){navShow('<div class="ng">현재 위치를 확인하는 중…</div>'+title);return;}
  var straight=hav(cur.lat,cur.lon,m.lat,m.lon);
  if(straight<40){if(!nav.spoken.arr){nav.spoken.arr=1;speak("목적지에 도착했습니다");}
   navShow('<div class="ng">📍 도착했습니다</div>'+title+'<div class="nb"><button class="dn" data-act="bdone" data-id="'+tid+'">✔ 방문 완료</button></div>');return;}
  var now=Date.now(),R=nav.route,off=false,ni=0;
  if(R){ni=nearIdx(R.path,cur.lat,cur.lon);off=hav(cur.lat,cur.lon,R.path[ni][0],R.path[ni][1])>120;}
  if(!nav.fetching&&((!R&&now-nav.lastFetch>(nav.err?10000:2000))||(R&&off&&now-nav.lastFetch>8000)||(R&&now-nav.lastFetch>60000)))navFetch(m);
  if(!R){navShow(nav.err?'<div class="ne">안내 경로를 불러오지 못했습니다 ('+esc(nav.err)+').<br>아래 카드의 카카오맵 길찾기 버튼을 이용하세요. 자동으로 다시 시도합니다.</div>'+title:'<div class="ng">경로를 찾는 중…</div>'+title);return;}
  if(off){navShow('<div class="ng">경로를 다시 찾는 중…</div><div class="ns">경로를 벗어났습니다 · 목적지까지 직선 '+(straight>=1000?(straight/1000).toFixed(1)+"km":Math.round(straight/10)*10+"m")+"</div>"+title);return;}
  var remain=Math.max(0,R.total-R.cum[ni]),mins=Math.max(1,Math.round(R.dur*(remain/R.total)/60)),ng=null;
  for(var k=0;k<R.guides.length;k++){if(R.guides[k].i>ni){ng=R.guides[k];break;}}
  var gd=ng?Math.max(0,R.cum[ng.i]-R.cum[ni]):remain,fmt=function(x){return x>=1000?(x/1000).toFixed(1)+"km":(Math.round(x/10)*10)+"m";};
  var gt=ng?((ng.n&&ng.n!==ng.t?esc(ng.n)+" · ":"")+esc(ng.t)):"목적지";
  if(ng){var th=gd<=80?80:(gd<=300?300:0);if(th){var key=ng.i+"_"+th;if(!nav.spoken[key]){nav.spoken[key]=1;if(th===80)nav.spoken[ng.i+"_300"]=1;speak((th>80?fmt(gd)+" 앞 ":"")+ng.t);}}}
  navShow('<div class="ng">▶ '+fmt(gd)+" 앞 · "+gt+'</div><div class="ns">목적지까지 '+fmt(remain)+" · 약 "+mins+"분</div>"+title);
 }

 var app=document.getElementById("app");
 app.addEventListener("click",function(e){var t=e.target.closest("[data-act]");if(!t)return;var a=t.getAttribute("data-act"),i=+t.getAttribute("data-i"),id=t.getAttribute("data-id");
  if(a==="up")move(i,id,-1);else if(a==="down")move(i,id,1);else if(a==="focus")focus(i,id);
  else if(a==="resetord"){delete ST.ord[i];save();refresh();}
  else if(a==="bdone"){ST.done[id]=Date.now();save();refresh();}
  else if(a==="navstart")navStart();else if(a==="navstop")navStop();else if(a==="navvoice"){nav.voice=!nav.voice;navUpdate();}
  else if(a==="rstdone"||a==="rstord"||a==="rstall"){var sc=view<0?days.map(function(x,j){return j}):[view],msg=a==="rstdone"?"완료 표시를":a==="rstord"?"순서 변경을":"완료 표시와 순서 변경을";
   if(confirm((view<0?"전체 일차의 ":days[view].day+"의 ")+msg+" 초기화할까요?")){sc.forEach(function(j){if(a!=="rstord")days[j].def.forEach(function(x){delete ST.done[x]});if(a!=="rstdone")delete ST.ord[j];});save();document.getElementById("rstbox").innerHTML="";refresh();}}
  else if(a==="rstclose")document.getElementById("rstbox").innerHTML="";
  else if(a==="resetall"){if(confirm("모든 완료 표시와 순서 변경을 지울까요?")){ST.done={};ST.ord={};save();refresh();}}});
 app.addEventListener("change",function(e){var t=e.target;if(!t.getAttribute||t.getAttribute("data-act")!=="done")return;var id=t.getAttribute("data-id");
  if(t.checked)ST.done[id]=Date.now();else delete ST.done[id];save();refresh();});
 var me=null,acc=null,wid=null,first=true,last=null,lb=document.createElement("button");
 lb.textContent="📍 내 위치";lb.style.background="#1d6fd8";lb.style.color="#fff";tabs.appendChild(lb);
 var rb=document.createElement("button");rb.textContent="↺ 초기화";rb.style.background="#e63946";rb.style.color="#fff";tabs.appendChild(rb);
 rb.onclick=function(){var el=document.getElementById("rstbox");if(el.innerHTML){el.innerHTML="";return;}
  el.innerHTML='<div class="navbox" style="background:#fff3f3;border-color:#e63946"><b>초기화 범위: '+(view<0?"전체 일차":esc(days[view].day))+'</b><div class="nb"><button class="mv" data-act="rstdone">완료 표시만</button><button class="mv" data-act="rstord">순서만 원래대로</button><button class="mv" data-act="rstall">완료+순서 모두</button><button class="mv" data-act="rstclose">닫기</button></div></div>';};
 function onPos(p){var pos=new kakao.maps.LatLng(p.coords.latitude,p.coords.longitude);cur={lat:p.coords.latitude,lon:p.coords.longitude};
  if(!me){var dot=document.createElement("div");dot.style.cssText="width:16px;height:16px;border-radius:50%;background:#1a73e8;border:3px solid #fff;box-shadow:0 0 6px #1a73e8";
   me=new kakao.maps.CustomOverlay({position:pos,content:dot,xAnchor:0.5,yAnchor:0.5,zIndex:10});me.setMap(map);
   acc=new kakao.maps.Circle({map:map,center:pos,radius:p.coords.accuracy,strokeWeight:1,strokeColor:"#1a73e8",strokeOpacity:0.5,fillColor:"#1a73e8",fillOpacity:0.12});}
  else{me.setPosition(pos);acc.setPosition(pos);acc.setRadius(p.coords.accuracy);}
  last=pos;if(first&&!nav.on){map.setCenter(pos);first=false;}navUpdate();}
 function startWatch(){if(wid!==null)return true;if(!navigator.geolocation){alert("이 기기는 위치 기능을 지원하지 않습니다.");return false;}
  wid=navigator.geolocation.watchPosition(onPos,function(){alert("위치를 가져오지 못했습니다. 폰의 위치 권한과 브라우저의 위치 허용을 확인하세요.");wid=null;},{enableHighAccuracy:true,maximumAge:5000,timeout:20000});return true;}
 lb.onclick=function(){if(wid!==null){if(last)map.setCenter(last);return;}startWatch();};
 show(-1);
}
async function go(pw){try{var D=await dec(pw);localStorage.setItem("pw",pw);render(D);}catch(e){document.getElementById("err").textContent="비밀번호가 맞지 않거나 지도를 불러오지 못했습니다.";localStorage.removeItem("pw");}}
document.getElementById("f").onsubmit=function(e){e.preventDefault();go(document.getElementById("pw").value);};
if(localStorage.getItem("pw"))go(localStorage.getItem("pw"));
</script></body></html>"""

def make_hosted_page(results, start, out="docs/index.html"):
    import base64, hashlib
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        print("암호화 도구가 없습니다. 먼저 'pip install cryptography' 를 실행하세요."); return
    data = {"rest": REST_API_KEY, "start": {"lat": start[1], "lon": start[0], "addr": START_ADDRESS},
            "days": [{"day": d, "total_km": round(cd/1000, 1), "marks": mk} for d, cd, mk in results]}
    salt, iv, it = os.urandom(16), os.urandom(12), 200000
    key = hashlib.pbkdf2_hmac("sha256", HOSTED_PASSWORD.encode("utf-8"), salt, it, 32)
    ct = AESGCM(key).encrypt(iv, json.dumps(data, ensure_ascii=False).encode("utf-8"), None)
    enc = {"salt": base64.b64encode(salt).decode(), "iv": base64.b64encode(iv).decode(),
           "ct": base64.b64encode(ct).decode(), "it": it}
    html = HOSTED_HTML.replace("__KEY__", KAKAO_JS_KEY).replace("__ENC__", json.dumps(enc))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write(html)
    print("인터넷 게시용 파일:", out)

def main():
    df = pd.read_excel(INPUT_FILE, dtype=str)
    acol = next((c for c in (ADDRESS_COLUMN, "주소(번지)", "주소") if c in df.columns), None)
    if acol is None:
        sys.exit("주소 열을 찾지 못했습니다. 제목을 확인하세요.")
    df = df.dropna(subset=[acol]).reset_index(drop=True)
    def col(*cands):
        for c in cands:
            if c in df.columns:
                return [("" if pd.isna(v) else str(v).strip()) for v in df[c]]
        return [""] * len(df)
    people = list(zip(col("이름", "성명"), col(acol), col("전화번호", "핸드폰", "휴대폰"), col("마을", "마을명")))
    groups, used = [], set()
    for sheet, key in DAYS:
        g = [p for p in people if key in p[1]]
        used.update(id(p) for p in g); groups.append((sheet, g))
    rest = [p for p in people if id(p) not in used]
    if rest:
        groups.append((OTHER_SHEET, rest))
    start = geocode(START_ADDRESS)
    if start is None:
        sys.exit("출발지 주소의 좌표를 찾지 못했습니다.")
    summary, results = [], []
    with pd.ExcelWriter(OUTPUT_FILE) as xw:
        for sheet, g in groups:
            if not g: continue
            print(f"[{sheet}] {len(g)}명")
            rows, cd, ct, marks = plan_day(g, start)
            results.append((sheet, cd, marks))
            pd.DataFrame(rows).to_excel(xw, sheet_name=sheet, index=False)
            summary.append({"일차": sheet, "방문 인원": len(g), "총거리(km)": round(cd/1000, 1), "총시간(분)": round(ct/60)})
            print(f"  -> {cd/1000:.1f} km, 약 {ct/60:.0f} 분")
        pd.DataFrame(summary).to_excel(xw, sheet_name="요약", index=False)
    make_map(results, start)
    make_phone_page(results, start)
    if "여기에" not in HOSTED_PASSWORD:
        make_hosted_page(results, start)
    else:
        print("HOSTED_PASSWORD 를 정하면 인터넷 게시용(docs/index.html)도 만들어집니다.")
    if "여기에" not in KAKAO_JS_KEY:
        make_kakao_map(results, start)
    else:
        print("KAKAO_JS_KEY 가 비어 있어 카카오맵 지도는 만들지 않았습니다.")
    print("완료:", OUTPUT_FILE, "/ 지도.html / 방문목록_폰용.html")

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        serve()
    else:
        main()
