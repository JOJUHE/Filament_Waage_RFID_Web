# =========================================================
# ESP32-S3 FILAMENT-WAAGE mit OpenPrintTag (ISO 15693)
#
# Pinbelegung:
#   HX711:  DOUT=4, SCK=5
#   PN5180: MOSI=35, MISO=37, SCK=36, NSS=10, BUSY=38, RST=39
#   Buzzer: GPIO 2
#   DFPlayer: UART1 TX=17, RX=16
# =========================================================

import network, utime, socket, gc, os, json
from machine import Pin, UART, PWM, WDT
import machine

wdt = WDT(timeout=120000)
start_ticks = utime.ticks_ms()

# ================= WLAN =================
SSID     = "DEIN_WLAN"
PASSWORD = "DEIN_PASSWORT"

def wifi_connect():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    wlan.connect(SSID, PASSWORD)
    print("[WIFI] Verbinde...")
    for _ in range(50):
        if wlan.isconnected():
            break
        utime.sleep_ms(200)
    if not wlan.isconnected():
        print("[WIFI] Verbindung fehlgeschlagen")
        return None
    print("[WIFI] IP:", wlan.ifconfig()[0])
    return wlan

wlan = wifi_connect()

# ================= HX711 =================
from hx711 import HX711
scale = HX711(dout=4, sck=5)
utime.sleep_ms(500)
scale.tare(10)

CAL_FILE = "scale_cal.json"

def load_calibration():
    try:
        with open(CAL_FILE, "r") as f:
            cal = json.load(f)
            scale.set_scale(cal.get("scale_factor", 1.0))
            scale.set_offset(cal.get("offset", 0))
            print("[CAL] Kalibrierung geladen")
    except:
        print("[CAL] Keine Kalibrierung – bitte kalibrieren!")

def save_calibration():
    try:
        with open(CAL_FILE, "w") as f:
            json.dump({"scale_factor": scale.get_scale(), "offset": scale.OFFSET}, f)
    except Exception as e:
        print("[CAL] Speicherfehler:", e)

load_calibration()

# ================= PN5180 / OpenPrintTag =================
from pn5180 import PN5180
from openprinttag import read_tag, write_tag, update_consumed, MATERIAL_TYPES, MATERIAL_TYPE_IDS

nfc = PN5180(mosi=35, miso=37, sck=36, nss=10, busy=38, rst=39)
current_uid      = None
current_tag_data = None

# ================= DFPLAYER =================
uart_dfp = UART(1, baudrate=9600, tx=17, rx=16, timeout=200)
utime.sleep_ms(300)

def dfp_cmd(cmd, param=0):
    try:
        pkt = bytearray([0x7E, 0xFF, 0x06, cmd, 0x00,
                         (param >> 8) & 0xFF, param & 0xFF, 0xEF])
        uart_dfp.write(pkt)
    except Exception as e:
        print("[DFP]", e)

def dfp_set_vol(v): dfp_cmd(0x06, max(0, min(30, v)))
def dfp_play(n):    dfp_cmd(0x03, n)
dfp_set_vol(20)

# ================= BUZZER =================
_buz = Pin(2, Pin.OUT, value=0)

def buzz(freq=1000, ms=200, n=1):
    for _ in range(n):
        p = PWM(_buz, freq=freq, duty=512)
        utime.sleep_ms(ms)
        p.deinit()
        _buz.value(0)
        utime.sleep_ms(80)

def alarm_sound(): buzz(880, 300, 3); dfp_play(1)
def ok_sound():    buzz(1200, 80, 2)

# ================= MESSLOG =================
LOG_FILE = "filament_log.json"
MAX_LOG  = 50

def load_log():
    try:
        with open(LOG_FILE) as f: return json.load(f)
    except: return []

def save_log(entries):
    try:
        with open(LOG_FILE, "w") as f:
            json.dump(entries[-MAX_LOG:], f)
    except Exception as e:
        print("[LOG]", e)

log_entries = load_log()

def add_log(weight_g, note=""):
    t = utime.localtime()
    log_entries.append({
        "ts": "{:04d}-{:02d}-{:02d} {:02d}:{:02d}".format(t[0],t[1],t[2],t[3],t[4]),
        "g": weight_g, "note": note
    })
    save_log(log_entries)

# ================= ZUSTAND =================
SETTINGS_FILE = "settings.json"

def load_settings():
    try:
        with open(SETTINGS_FILE) as f: return json.load(f)
    except: return {}

def save_settings():
    try:
        with open(SETTINGS_FILE, "w") as f:
            json.dump({"spool_weight_g": spool_weight_g,
                       "alarm_threshold": alarm_threshold}, f)
    except Exception as e:
        print("[SETTINGS]", e)

_s             = load_settings()
spool_weight_g  = float(_s.get("spool_weight_g",  0.0))
alarm_threshold = float(_s.get("alarm_threshold", 50.0))

def get_uptime():
    sec = utime.ticks_diff(utime.ticks_ms(), start_ticks) // 1000
    return "{:02d}d {:02d}:{:02d}:{:02d}".format(
        sec // 86400, (sec % 86400) // 3600, (sec % 3600) // 60, sec % 60)

# ================= MATERIAL OPTIONEN fuer HTML =================
MATERIAL_OPTIONS = "".join(
    "<option>{}</option>".format(m) for m in sorted(MATERIAL_TYPE_IDS.keys())
)

# ================= HTML =================
HTML = """<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Filament-Waage</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0f1117;color:#e2e8f0;font-family:-apple-system,BlinkMacSystemFont,Arial,sans-serif;padding:14px}
h1{font-size:1.3rem;color:#7dd3fc;margin-bottom:14px;text-align:center}
.card{background:#1e2535;border-radius:12px;padding:14px;margin-bottom:12px;border:1px solid #2d3748}
.big{font-size:3.2rem;font-weight:700;text-align:center;color:#34d399;line-height:1}
.sub{font-size:0.8rem;text-align:center;color:#94a3b8;margin-top:2px}
.row{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.stat{flex:1;min-width:90px;background:#162032;border-radius:8px;padding:8px;text-align:center}
.stat .v{font-size:1.3rem;font-weight:700;color:#7dd3fc}
.stat .l{font-size:0.72rem;color:#64748b;margin-top:1px}
button{background:#2563eb;color:#fff;border:none;border-radius:8px;padding:9px 14px;
       font-size:0.85rem;cursor:pointer;flex:1;min-width:110px;margin:3px}
button.red{background:#dc2626} button.green{background:#16a34a} button.orange{background:#d97706}
button.sm{flex:0;padding:5px 10px;font-size:0.78rem;min-width:auto}
input,select{background:#162032;border:1px solid #2d3748;color:#e2e8f0;border-radius:6px;
             padding:7px 9px;width:100%;margin:3px 0;font-size:0.85rem}
label{font-size:0.78rem;color:#94a3b8;margin-top:5px;display:block}
.tag-box{background:#162032;border-radius:8px;padding:10px;font-size:0.8rem;color:#94a3b8}
.alarm{color:#f87171} .ok{color:#34d399}
.badge{display:inline-block;background:#1e40af;color:#bfdbfe;border-radius:4px;
       padding:2px 7px;font-size:0.72rem;margin-left:5px}
#status{text-align:center;padding:7px;border-radius:8px;margin-bottom:8px;
        font-size:0.82rem;display:none}
.log-entry{font-size:0.76rem;padding:3px 0;border-bottom:1px solid #1e2535;color:#94a3b8}
.hint{font-size:0.76rem;color:#34d399;margin-top:3px;display:none}
.temps{display:flex;gap:6px;flex-wrap:wrap;margin-top:4px}
.temps input{flex:1;min-width:60px}
</style>
</head>
<body>
<h1>Filament-Waage <span class="badge">PN5180 OpenPrintTag</span></h1>
<div id="status"></div>

<!-- GEWICHT -->
<div class="card">
  <div class="big" id="weight">{WEIGHT}</div>
  <div class="sub">Gramm Gesamtgewicht</div>
  <div class="row">
    <div class="stat"><div class="v" id="filament">{FILAMENT}</div><div class="l">Filament (g)</div></div>
    <div class="stat"><div class="v">{SPOOL}</div><div class="l">Spule leer (g)</div></div>
    <div class="stat"><div class="v {ALARM_CLASS}">{PCT}</div><div class="l">Restmenge</div></div>
    <div class="stat"><div class="v">{REMAINING}</div><div class="l">Rest (g)</div></div>
  </div>
  <div class="row" style="margin-top:10px">
    <button onclick="action('tare')">Tara</button>
    <button class="green" onclick="action('log')">Messen und loggen</button>
  </div>
</div>

<!-- SPULENGEWICHT -->
<div class="card">
  <div style="font-size:0.95rem;font-weight:600;margin-bottom:6px;color:#7dd3fc">Spulengewicht leer</div>
  <div style="font-size:0.75rem;color:#64748b;margin-bottom:8px">
    Typisch: Bambu ~250g, Prusament ~200g, Generic 100-160g. Schaetzen und spaeter mit leerer Spule korrigieren.
  </div>
  <div class="row" style="margin-bottom:6px">
    <button class="sm orange" onclick="quickSpool(100)">100g</button>
    <button class="sm orange" onclick="quickSpool(130)">130g</button>
    <button class="sm orange" onclick="quickSpool(160)">160g</button>
    <button class="sm orange" onclick="quickSpool(200)">200g</button>
    <button class="sm orange" onclick="quickSpool(250)">250g</button>
  </div>
  <div style="display:flex;gap:6px">
    <input id="spool_g" type="number" min="0" max="1000" placeholder="Gramm..." value="{SPOOL}" style="flex:1">
    <button class="orange" onclick="setSpool()" style="flex:0;width:auto">Speichern</button>
    <button class="green"  onclick="measureSpool()" style="flex:0;width:auto">Jetzt wiegen</button>
  </div>
  <div id="spool_hint" class="hint"></div>
</div>

<!-- OpenPrintTag -->
<div class="card">
  <div style="font-size:0.95rem;font-weight:600;margin-bottom:6px;color:#7dd3fc">
    OpenPrintTag (ISO 15693 / ICODE SLIX)
  </div>
  <div id="taginfo" class="tag-box">{TAG_INFO}</div>

  <div class="row" style="margin-top:8px">
    <button class="orange" onclick="action('nfc_read')">Tag lesen</button>
    <button class="green"  onclick="writeTag()">Tag schreiben</button>
    <button onclick="action('nfc_update')" title="Verbrauchten Anteil aktualisieren">Verbrauch updaten</button>
  </div>

  <label>Hersteller / Brand</label>
  <input id="brand" type="text" placeholder="z.B. Prusament, Bambu, Polymaker" value="{TAG_BRAND}">

  <label>Material</label>
  <select id="material">{MATERIAL_OPTIONS}</select>

  <label>Farbe (HEX)</label>
  <input id="color" type="color" value="{TAG_COLOR_HEX}" style="height:36px;padding:2px">

  <label>Farb-Name</label>
  <input id="color_name" type="text" placeholder="z.B. Galaxy Black" value="{TAG_COLOR_NAME}">

  <label>Drucktemperaturen Nozzle / Bett</label>
  <div class="temps">
    <input id="nozzle_min" type="number" placeholder="Nozzle min" value="{NOZZLE_MIN}">
    <input id="nozzle_max" type="number" placeholder="Nozzle max" value="{NOZZLE_MAX}">
    <input id="bed_min"    type="number" placeholder="Bett min"   value="{BED_MIN}">
    <input id="bed_max"    type="number" placeholder="Bett max"   value="{BED_MAX}">
  </div>

  <label>Durchmesser (mm)</label>
  <input id="diameter" type="number" step="0.01" value="{DIAMETER}" placeholder="1.75">

  <label>Urspruengliches Gewicht der Spule mit Filament (g)</label>
  <input id="full_weight" type="number" placeholder="z.B. 1000" value="{FULL_WEIGHT}">
</div>

<!-- KALIBRIERUNG -->
<div class="card">
  <div style="font-size:0.95rem;font-weight:600;margin-bottom:6px;color:#7dd3fc">Kalibrierung</div>
  <div style="font-size:0.75rem;color:#64748b;margin-bottom:6px">
    Leere Waage tarieren, dann bekanntes Gewicht auflegen und Wert eingeben.
  </div>
  <div style="display:flex;gap:6px">
    <input id="cal_weight" type="number" placeholder="Bekanntes Gewicht (g)" style="flex:1">
    <button onclick="calibrate()" style="flex:0;width:auto">Kalibrieren</button>
  </div>
  <div style="margin-top:6px;font-size:0.78rem;color:{CAL_COLOR}">{CAL_STATUS}</div>
</div>

<!-- ALARM -->
<div class="card">
  <div style="font-size:0.95rem;font-weight:600;margin-bottom:6px;color:#7dd3fc">Alarm</div>
  <div style="display:flex;gap:6px">
    <input id="alarm_thresh" type="number" value="{ALARM}" style="flex:1">
    <button onclick="setAlarm()" style="flex:0;width:auto">Alarm bei (g) setzen</button>
  </div>
</div>

<!-- LOG -->
<div class="card">
  <div style="font-size:0.95rem;font-weight:600;margin-bottom:6px;color:#7dd3fc">
    Messlog
    <button class="red sm" onclick="action('clear_log')" style="float:right">Loeschen</button>
  </div>
  <div id="loglist">{LOG_HTML}</div>
</div>

<div style="text-align:center;font-size:0.72rem;color:#475569;margin-top:6px">
  Uptime: {UPTIME} | Kalibrierung: {CAL_FACTOR}
</div>

<script>
function showStatus(msg, ok){
  var s=document.getElementById('status');
  s.style.display='block';
  s.style.background=ok?'#14532d':'#450a0a';
  s.style.color=ok?'#86efac':'#fca5a5';
  s.textContent=msg;
  setTimeout(function(){s.style.display='none'},3500);
}
function action(a){
  fetch('/action?a='+a).then(function(r){return r.json();}).then(function(d){
    showStatus(d.msg,d.ok);
    if(a==='nfc_read'&&d.tag) fillTagFields(d.tag);
    setTimeout(refreshWeight,400);
  }).catch(function(e){showStatus('Fehler: '+e,false);});
}
function refreshWeight(){
  fetch('/weight').then(function(r){return r.json();}).then(function(d){
    if(d.weight!==null) document.getElementById('weight').textContent=d.weight.toFixed(1);
    if(d.filament!==null) document.getElementById('filament').textContent=d.filament.toFixed(1);
  }).catch(function(){});
}
function calibrate(){
  var g=document.getElementById('cal_weight').value;
  if(!g){showStatus('Bitte Gewicht eingeben',false);return;}
  fetch('/action?a=calibrate&g='+g).then(function(r){return r.json();}).then(function(d){showStatus(d.msg,d.ok);});
}
function setSpool(){
  var g=document.getElementById('spool_g').value;
  if(!g||g<0){showStatus('Ungueltig',false);return;}
  fetch('/action?a=spool&g='+g).then(function(r){return r.json();}).then(function(d){
    showStatus(d.msg,d.ok); setTimeout(refreshWeight,300);
  });
}
function quickSpool(g){
  document.getElementById('spool_g').value=g; setSpool();
}
function measureSpool(){
  fetch('/action?a=measure_spool').then(function(r){return r.json();}).then(function(d){
    showStatus(d.msg,d.ok);
    if(d.ok&&d.g){
      document.getElementById('spool_g').value=Math.round(d.g);
      var h=document.getElementById('spool_hint');
      h.textContent='Gemessen: '+d.g.toFixed(1)+'g gespeichert!';
      h.style.display='block';
      setTimeout(function(){h.style.display='none';},5000);
    }
  });
}
function setAlarm(){
  var g=document.getElementById('alarm_thresh').value;
  fetch('/action?a=alarm&g='+g).then(function(r){return r.json();}).then(function(d){showStatus(d.msg,d.ok);});
}
function writeTag(){
  var p='brand='+encodeURIComponent(document.getElementById('brand').value)
    +'&mat='+encodeURIComponent(document.getElementById('material').value)
    +'&col='+encodeURIComponent(document.getElementById('color').value)
    +'&col_name='+encodeURIComponent(document.getElementById('color_name').value)
    +'&nm='+document.getElementById('nozzle_min').value
    +'&nx='+document.getElementById('nozzle_max').value
    +'&bm='+document.getElementById('bed_min').value
    +'&bx='+document.getElementById('bed_max').value
    +'&dia='+document.getElementById('diameter').value
    +'&fw='+document.getElementById('full_weight').value
    +'&sp='+document.getElementById('spool_g').value;
  fetch('/action?a=nfc_write&'+p).then(function(r){return r.json();}).then(function(d){showStatus(d.msg,d.ok);});
}
function fillTagFields(t){
  if(t.brand)      document.getElementById('brand').value=t.brand;
  if(t.material)   document.getElementById('material').value=t.material;
  if(t.color)      document.getElementById('color').value=t.color;
  if(t.color_name) document.getElementById('color_name').value=t.color_name;
  if(t.nozzle_min) document.getElementById('nozzle_min').value=t.nozzle_min;
  if(t.nozzle_max) document.getElementById('nozzle_max').value=t.nozzle_max;
  if(t.bed_min)    document.getElementById('bed_min').value=t.bed_min;
  if(t.bed_max)    document.getElementById('bed_max').value=t.bed_max;
  if(t.diameter)   document.getElementById('diameter').value=t.diameter;
  if(t.weight)     document.getElementById('full_weight').value=t.weight;
  var info='Brand: '+t.brand+' | '+t.material+' '+t.color_name
    +' | '+t.weight+'g | Rest: '+t.remaining_weight+'g'
    +' | Nozzle: '+t.nozzle_min+'-'+t.nozzle_max+'C';
  document.getElementById('taginfo').textContent=info;
}
setInterval(refreshWeight,3000);
</script>
</body>
</html>
"""

def build_html():
    global current_tag_data
    w = scale.get_grams(3)
    filament = None
    if w is not None and spool_weight_g > 0:
        filament = max(0, w - spool_weight_g)

    alarm_class = ""
    pct = "--"
    remaining = "--"
    if filament is not None:
        remaining = str(round(filament))
        td = current_tag_data
        max_f = float(td["weight"] - (spool_weight_g or 0)) if td and td.get("weight") else 1000.0
        if max_f <= 0: max_f = 1000.0
        pct_val = min(100, round(filament / max_f * 100))
        pct = "{}%".format(pct_val)
        alarm_class = "alarm" if filament < alarm_threshold else "ok"

    log_html = "".join(
        '<div class="log-entry">{} <b>{}g</b> {}</div>'.format(
            e.get("ts",""), e.get("g",""), e.get("note",""))
        for e in reversed(log_entries[-20:])
    ) or '<div style="color:#475569;font-size:0.78rem">Noch keine Messungen</div>'

    td = current_tag_data or {}
    tag_info = "Kein Tag gelesen - ICODE SLIX/SLIX2 Tag auflegen und 'Tag lesen' druecken"
    if td:
        tag_info = "{} {} {} | {}g gesamt | {}g Rest | Nozzle {}-{}C | Bett {}-{}C".format(
            td.get("brand",""), td.get("material",""), td.get("color_name",""),
            td.get("weight",0), td.get("remaining_weight",0),
            td.get("nozzle_min",""), td.get("nozzle_max",""),
            td.get("bed_min",""), td.get("bed_max",""))

    cal_ok     = scale.get_scale() != 1.0
    cal_status = "Kalibriert (Faktor: {:.2f})".format(scale.get_scale()) if cal_ok else "Nicht kalibriert - bitte kalibrieren!"
    cal_color  = "#34d399" if cal_ok else "#f87171"

    page = HTML
    page = page.replace("{MATERIAL_OPTIONS}", MATERIAL_OPTIONS)
    page = page.replace("{WEIGHT}",     "{:.1f}".format(w) if w is not None else "--")
    page = page.replace("{FILAMENT}",   "{:.1f}".format(filament) if filament is not None else "--")
    page = page.replace("{SPOOL}",      "{:.0f}".format(spool_weight_g))
    page = page.replace("{PCT}",        pct)
    page = page.replace("{REMAINING}",  remaining)
    page = page.replace("{ALARM_CLASS}",alarm_class)
    page = page.replace("{TAG_INFO}",   tag_info)
    page = page.replace("{TAG_BRAND}",  td.get("brand",""))
    page = page.replace("{TAG_COLOR_HEX}",  td.get("color","#ffffff"))
    page = page.replace("{TAG_COLOR_NAME}", td.get("color_name",""))
    page = page.replace("{NOZZLE_MIN}", str(td.get("nozzle_min", 200)))
    page = page.replace("{NOZZLE_MAX}", str(td.get("nozzle_max", 220)))
    page = page.replace("{BED_MIN}",    str(td.get("bed_min", 50)))
    page = page.replace("{BED_MAX}",    str(td.get("bed_max", 60)))
    page = page.replace("{DIAMETER}",   str(td.get("diameter", 1.75)))
    page = page.replace("{FULL_WEIGHT}",str(td.get("weight", "")))
    page = page.replace("{LOG_HTML}",   log_html)
    page = page.replace("{ALARM}",      str(alarm_threshold))
    page = page.replace("{CAL_STATUS}", cal_status)
    page = page.replace("{CAL_COLOR}",  cal_color)
    page = page.replace("{CAL_FACTOR}", "{:.2f}".format(scale.get_scale()))
    page = page.replace("{UPTIME}",     get_uptime())
    return page

# ================= HTTP HELPERS =================
def read_request(c):
    req = b""
    c.settimeout(0.3)
    try:
        while True:
            chunk = c.recv(512)
            if not chunk: break
            req += chunk
            if b"\r\n\r\n" in req: break
    except: pass
    return req.decode("utf-8", "ignore")

def get_param(req, name):
    try:
        val = req.split(name + "=")[1].split("&")[0].split(" ")[0]
        return val.replace("%20"," ").replace("+"," ").replace("%23","#").replace("%2F","/")
    except: return None

def json_resp(c, data):
    body = json.dumps(data)
    c.sendall("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
              "Connection: close\r\n\r\n" + body)

def html_resp(c, html):
    c.sendall("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=UTF-8\r\n"
              "Connection: close\r\nCache-Control: no-cache\r\n\r\n")
    for i in range(0, len(html), 512):
        c.sendall(html[i:i+512])

# ================= ACTION HANDLER =================
def handle_action(c, req):
    global spool_weight_g, alarm_threshold, current_tag_data

    a = get_param(req, "a")
    if not a: json_resp(c, {"ok": False, "msg": "Unbekannte Aktion"}); return

    if a == "tare":
        scale.tare(15)
        save_calibration()
        json_resp(c, {"ok": True, "msg": "Tara gesetzt!"})

    elif a == "calibrate":
        g = get_param(req, "g")
        try:
            f = scale.calibrate(float(g))
            if f:
                save_calibration()
                json_resp(c, {"ok": True, "msg": "Kalibriert! Faktor: {:.2f}".format(f)})
            else:
                json_resp(c, {"ok": False, "msg": "Kalibrierung fehlgeschlagen"})
        except Exception as e:
            json_resp(c, {"ok": False, "msg": str(e)})

    elif a == "spool":
        try:
            spool_weight_g = float(get_param(req, "g"))
            save_settings()
            json_resp(c, {"ok": True, "msg": "Spulengewicht: {:.0f}g gespeichert".format(spool_weight_g)})
        except:
            json_resp(c, {"ok": False, "msg": "Ungueltig"})

    elif a == "measure_spool":
        w = scale.get_grams(15)
        if w is None:
            json_resp(c, {"ok": False, "msg": "Waage nicht kalibriert!"}); return
        if not (0 < w < 1000):
            json_resp(c, {"ok": False, "msg": "Wert ausserhalb Bereich: {:.1f}g".format(w)}); return
        spool_weight_g = w
        save_settings()
        json_resp(c, {"ok": True, "msg": "Gemessen: {:.1f}g".format(w), "g": w})

    elif a == "alarm":
        try:
            alarm_threshold = float(get_param(req, "g"))
            save_settings()
            json_resp(c, {"ok": True, "msg": "Alarm bei {}g".format(alarm_threshold)})
        except:
            json_resp(c, {"ok": False, "msg": "Ungueltig"})

    elif a == "log":
        w = scale.get_grams(10)
        if w is None:
            json_resp(c, {"ok": False, "msg": "Waage nicht kalibriert!"}); return
        filament = max(0, w - spool_weight_g) if spool_weight_g > 0 else w
        mat = current_tag_data.get("material","") if current_tag_data else ""
        brand = current_tag_data.get("brand","") if current_tag_data else ""
        note = "{} {} {:.0f}g Filament".format(brand, mat, filament)
        add_log(round(w, 1), note.strip())
        json_resp(c, {"ok": True, "msg": "Gespeichert: {:.1f}g".format(w)})

    elif a == "clear_log":
        log_entries.clear(); save_log(log_entries)
        json_resp(c, {"ok": True, "msg": "Log geloescht"})

    elif a == "nfc_read":
        uid, data = read_tag(nfc)
        if data is None:
            json_resp(c, {"ok": False, "msg": "Kein OpenPrintTag gefunden - ICODE SLIX/SLIX2 auflegen!"}); return
        current_tag_data = data
        json_resp(c, {"ok": True, "msg": "Tag gelesen: {} {}".format(data.get("brand",""), data.get("material","")), "tag": data})

    elif a == "nfc_write":
        w = scale.get_grams(10) or 0
        sp = float(get_param(req, "sp") or "0")
        fw = float(get_param(req, "fw") or "1000")
        consumed = max(0, fw - max(0, w - sp))
        tag_dict = {
            "brand":        get_param(req, "brand") or "",
            "material":     get_param(req, "mat") or "PLA",
            "color":        get_param(req, "col") or "#ffffff",
            "color_name":   get_param(req, "col_name") or "",
            "nozzle_min":   int(get_param(req, "nm") or 200),
            "nozzle_max":   int(get_param(req, "nx") or 220),
            "bed_min":      int(get_param(req, "bm") or 50),
            "bed_max":      int(get_param(req, "bx") or 60),
            "diameter":     float(get_param(req, "dia") or 1.75),
            "weight":       int(fw),
            "consumed_weight": int(consumed),
            "length":       int(fw / 2.5),  # Grobe Schaetzung: 1g PLA ~0.4m
        }
        ok = write_tag(nfc, tag_dict)
        if ok:
            current_tag_data, _ = read_tag(nfc)
            ok_sound()
            json_resp(c, {"ok": True, "msg": "OpenPrintTag geschrieben! {} {}".format(
                          tag_dict["brand"], tag_dict["material"])})
        else:
            json_resp(c, {"ok": False, "msg": "Schreiben fehlgeschlagen - Tag neu auflegen!"})

    elif a == "nfc_update":
        w = scale.get_grams(10)
        if w is None:
            json_resp(c, {"ok": False, "msg": "Waage nicht kalibriert!"}); return
        if current_tag_data is None:
            json_resp(c, {"ok": False, "msg": "Erst Tag lesen!"}); return
        full_w = current_tag_data.get("weight", 1000)
        consumed = max(0, full_w - max(0, w - spool_weight_g))
        ok = update_consumed(nfc, consumed)
        if ok:
            current_tag_data["consumed_weight"] = int(consumed)
            current_tag_data["remaining_weight"] = max(0, full_w - int(consumed))
            json_resp(c, {"ok": True, "msg": "Verbrauch aktualisiert: {:.0f}g verbraucht".format(consumed)})
        else:
            json_resp(c, {"ok": False, "msg": "Update fehlgeschlagen"})
    else:
        json_resp(c, {"ok": False, "msg": "Unbekannt: " + a})

def handle_weight(c):
    w = scale.get_grams(3)
    filament = max(0, w - spool_weight_g) if w is not None and spool_weight_g > 0 else None
    json_resp(c, {"weight": round(w,1) if w else None,
                  "filament": round(filament,1) if filament is not None else None})

# ================= SOCKET =================
srv = socket.socket()
srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
srv.bind(("", 80))
srv.listen(2)
srv.settimeout(3)
if wlan:
    print("[SERVER] http://{}".format(wlan.ifconfig()[0]))

# ================= MAIN LOOP =================
last_alarm_check = utime.ticks_ms()

while True:
    wdt.feed()

    # Alarm alle 10s
    if utime.ticks_diff(utime.ticks_ms(), last_alarm_check) > 10000:
        last_alarm_check = utime.ticks_ms()
        if scale.get_scale() != 1.0 and spool_weight_g > 0:
            w = scale.get_grams(3)
            if w is not None and 0 < (w - spool_weight_g) < alarm_threshold:
                print("[ALARM] Filament niedrig!")
                alarm_sound()

    if wlan and not wlan.isconnected():
        wlan = wifi_connect()
        if not wlan:
            utime.sleep(2); continue

    c = None
    try:
        c, addr = srv.accept()
        req = read_request(c)
        if not req.strip():
            pass
        elif "GET /weight" in req:
            handle_weight(c)
        elif "GET /action" in req:
            handle_action(c, req)
        elif "GET /" in req:
            html_resp(c, build_html())
    except:
        pass
    finally:
        if c:
            try: c.close()
            except: pass

    gc.collect()
    utime.sleep_ms(100)
