# =========================================================
# ESP32-S3 FILAMENT-WAAGE mit OpenPrintTag (ISO 15693)
#
# Pinbelegung:
#   HX711:  DOUT=4, SCK=5
#   PN5180: MOSI=35, MISO=37, SCK=36, NSS=10, BUSY=38, RST=39
#   Buzzer: GPIO 2
#   DFPlayer: UART1 TX=17, RX=16
# =========================================================

import network, utime, socket, gc, json
from machine import Pin, UART, PWM, WDT
import neopixel

FW_VERSION = "01.00R007 from 22.02.2026"
print("[FW] Version:", FW_VERSION)

wdt = WDT(timeout=220000)
start_ticks = utime.ticks_ms()
np = neopixel.NeoPixel(Pin(48), 1)
np[0] = (5, 0, 0)   # Rot = Safe Mode# Onboard-Neopixel ESP32-S3
np.write()
cached_weight = None
# ===== MEDIAN-FILTER (5 Punkte) =====
_weight_buf = []          # Ringpuffer der letzten Rohwerte
_MEDIAN_N   = 5           # Fenstergröße – ungerade Zahl empfohlen

def _median_push(val):
    """Wert in Puffer schieben, Median zurückgeben."""
    _weight_buf.append(val)
    if len(_weight_buf) > _MEDIAN_N:
        _weight_buf.pop(0)
    if len(_weight_buf) < 3:
        return val                    # Wenige Punkte → Rohwert
    s = sorted(_weight_buf)
    return s[len(s) // 2]            # Median
TIMEZONE_OFFSET = 3600  # Sekunden = 1 Stunde (Winter UTC+1) Im Sommer einfach auf 7200 ändern.
# ===== AUTO NFC GEWICHTS-UPDATE =====
auto_update_threshold_g = 5
auto_update_max_jump_g  = 15   # Alles darüber = unrealistisch
last_written_consumed   = None
nfc_write_event         = False   # Chart-Signal: True wenn Schwellwert überschritten
last_chart_weight       = None    # letzter Gewichtswert der einen Chart-Punkt erzeugt hat

# ================= WLAN =================

def sync_time():
    try:
        import ntptime
        ntptime.settime()
        print("[NTP] Zeit synchronisiert")
    except Exception as e:
        print("[NTP] Fehler:", e)


SSID = "JOJU_Net"
PASSWORD = "7297597020208224"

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
    np[0] = (0, 5, 0)    # Grün = Normalstart
    np.write()
    return wlan

wlan = wifi_connect()
if wlan:
    sync_time()   # <-- direkt nach wifi_connect()
    # Zeit ausgeben
    t = utime.localtime(utime.time() + TIMEZONE_OFFSET) 
    print("Zeit gestellt auf: {:04d}-{:02d}-{:02d} {:02d}:{:02d}:{:02d}".format(
        t[0], t[1], t[2], t[3], t[4], t[5])) 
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
    save_extra_backup()
load_calibration()

# ================= PN5180 / OpenPrintTag =================
from pn5180 import PN5180
from openprinttag import read_tag, write_tag, update_consumed, MATERIAL_TYPES, MATERIAL_TYPE_IDS

nfc = PN5180(mosi=35, miso=37, sck=36, nss=10, busy=38, rst=39)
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
        p = PWM(_buz, freq=freq, duty=128) # 512 = 50% = laut 1024 sehr laut 128 sehr leise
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

def auto_update_nfc_weight():
    global current_tag_data, last_written_consumed

    if current_tag_data is None:
        return

    if scale.get_scale() == 1.0:
        return

    if spool_weight_g <= 0:
        return

    w = scale.get_grams(3)
    if w is None:
        return

    full_w = current_tag_data.get("weight", 1000)
    consumed = max(0, full_w - max(0, w - spool_weight_g))
    consumed = int(consumed)

    if last_written_consumed is None:
        last_written_consumed = consumed
        return

    delta = consumed - last_written_consumed

    # Nur positive Änderungen (Verbrauch steigt)
    if delta <= 0:
        return

    # Mindeständerung erreicht?
    if delta < auto_update_threshold_g:
        return

    # Unplausibler Sprung? (Spule gestoßen / entnommen)
    if delta > auto_update_max_jump_g:
        print("[AUTO NFC] Sprung ignoriert:", delta, "g")
        return

    # Alles ok -> schreiben
    ok = update_consumed(nfc, consumed)

    nfc_write_event = True   # Trigger immer setzen – egal ob Tag da oder nicht
    if ok:
        current_tag_data["consumed_weight"] = consumed
        current_tag_data["remaining_weight"] = max(0, full_w - consumed)
        last_written_consumed = consumed
        print("[AUTO NFC] Automatisch geschrieben:", consumed, "g")
    else:
        print("[AUTO NFC] Schreiben fehlgeschlagen – Messpunkt trotzdem gesetzt")

def check_chart_trigger():
    """Setzt nfc_write_event sobald sich das Gewicht um den Schwellwert geändert hat.
    Läuft unabhängig vom Tag – funktioniert auch ohne NFC-Tag."""
    global nfc_write_event, last_chart_weight
    if cached_weight is None:
        return
    if last_chart_weight is None:
        last_chart_weight = cached_weight
        return
    delta = abs(cached_weight - last_chart_weight)
    if delta >= auto_update_threshold_g:
        nfc_write_event   = True
        last_chart_weight = cached_weight
        print("[CHART] Trigger: {:.1f}g Änderung → Messpunkt".format(delta))

# ================= ZUSATZ-BACKUP =================
EXTRA_FILE = "extra_backup.json"

def save_extra_backup():
    try:
        data = {
            "timestamp": utime.time(),
            "spool_weight_g": spool_weight_g,
            "alarm_threshold": alarm_threshold,
            "scale_factor": scale.get_scale(),
            "scale_offset": scale.OFFSET,
            "log_entries": log_entries[-50:],
            "last_tag": current_tag_data
        }
        with open(EXTRA_FILE, "w") as f:
            json.dump(data, f)
    except Exception as e:
        print("[EXTRA BACKUP ERROR]", e)


def add_log(weight_g, note=""):
    t = utime.localtime(utime.time() + TIMEZONE_OFFSET)  # <-- Offset addieren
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
        save_extra_backup()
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
<link rel="apple-touch-icon" sizes="180x180" href="/icon_waage9.png">
<link rel="icon" type="image/png" href="/icon_waage9.png">
<meta name="apple-mobile-web-app-title" content="Filament-Waage">
<meta name="apple-mobile-web-app-capable" content="yes">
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
#chartCanvas{width:100%;border-radius:8px;display:block;background:#0f1117}
.chart-meta{display:flex;justify-content:space-between;font-size:0.72rem;color:#64748b;margin-top:4px}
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

<!-- LIVE GRAPH -->
<div class="card">
  <div style="font-size:0.95rem;font-weight:600;margin-bottom:8px;color:#7dd3fc;display:flex;align-items:center;justify-content:space-between">
    <span>Live-Gewichtsverlauf</span>
    <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;justify-content:flex-end">
      <select id="chart_range" style="width:auto;padding:4px 8px;font-size:0.75rem" onchange="chartRangeChanged()">
        <option value="0">10 min</option>
        <option value="1">30 min</option>
        <option value="2">1 Stunde</option>
        <option value="3">3 Stunden</option>
        <option value="4">8 Stunden</option>
        <option value="5">24 Stunden</option>
        <option value="6">72 Stunden</option>
      </select>
      <select id="chart_mode" style="width:auto;padding:4px 8px;font-size:0.75rem" onchange="chartModeChanged()">
        <option value="filament">Filament (g)</option>
        <option value="total">Gesamt (g)</option>
      </select>
      <button class="sm red" onclick="resetChart()" style="margin:0">Reset</button>
    </div>
  </div>
  <!-- NFC-only Modus Schalter -->
  <div style="display:flex;align-items:center;gap:10px;margin-bottom:8px;background:#162032;border-radius:8px;padding:8px 10px">
    <label class="nfc-toggle" style="position:relative;display:inline-block;width:40px;height:22px;margin:0;cursor:pointer">
      <input type="checkbox" id="nfc_only_toggle" onchange="nfcOnlyChanged()" style="opacity:0;width:0;height:0;position:absolute">
      <span style="position:absolute;inset:0;background:#2d3748;border-radius:11px;transition:.3s" id="nfc_tog_bg"></span>
      <span style="position:absolute;left:3px;top:3px;width:16px;height:16px;background:#fff;border-radius:50%;transition:.3s" id="nfc_tog_knob"></span>
    </label>
    <div>
      <div style="font-size:0.82rem;color:#e2e8f0">Nur bei NFC-Schreibvorgang plotten</div>
      <div style="font-size:0.72rem;color:#64748b" id="nfc_only_hint">Aus &ndash; plottet kontinuierlich</div>
    </div>
  </div>
  <canvas id="chartCanvas" height="180"></canvas>
  <div class="chart-meta">
    <span id="chart_min_label">Min: --</span>
    <span id="chart_points">0 Messpunkte</span>
    <span id="chart_max_label">Max: --</span>
  </div>
  <div style="font-size:0.72rem;color:#475569;margin-top:4px;text-align:center" id="chart_range_hint">
    Speichert alle 5s einen Punkt &bull; Puffer: 1000 Punkte &bull; Reset bei Tara automatisch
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
    
    <hr style="margin:10px 0;border:0;border-top:1px solid #2d3748">

    <label>Auto-Update bei Verbrauchsänderung (g)</label>
    <div style="display:flex;gap:6px">
    <input id="auto_thr" type="number" min="1" max="100" value="{AUTO_THR}" style="flex:1">
    <button class="green" onclick="setAutoThr()" style="flex:0;width:auto">Speichern</button>
    </div>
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
  Uptime: {UPTIME} | Kalibrierung: {CAL_FACTOR} | Version: <span id="fw_ver">{VERSION}</span>
</div>

<script>
// ============================================================
// LIVE CHART
// ============================================================
var chartData   = [];          // [{t: ms, w: total_g, f: filament_g}]
var MAX_POINTS  = 1000;        // fester Puffer – Auflösung kommt vom Sample-Intervall
var chartMode   = 'filament';  // 'filament' oder 'total'
var lastChartPushT = 0;        // Zeitstempel des letzten gespeicherten Punkts

// Preset-Tabelle: [Label, Sample-Intervall ms, Zeitfenster ms]
var CHART_PRESETS = [
  ['10 min – 5s',    5000,          10 * 60 * 1000],
  ['30 min – 15s',   15000,         30 * 60 * 1000],
  ['1 h – 30s',      30000,         60 * 60 * 1000],
  ['3 h – 1min',     60000,      3 * 60 * 60 * 1000],
  ['8 h – 3min',     3*60000,    8 * 60 * 60 * 1000],
  ['24 h – 10min',   10*60000,  24 * 60 * 60 * 1000],
  ['72 h – 30min',   30*60000,  72 * 60 * 60 * 1000],
];
var chartPresetIdx = 0;  // Standard: 10 Minuten

function getPreset(){ return CHART_PRESETS[chartPresetIdx]; }
function chartSampleMs(){ return getPreset()[1]; }
function chartAgeMs(){    return getPreset()[2]; }

function chartModeChanged(){
  chartMode = document.getElementById('chart_mode').value;
  drawChart();
}

function chartRangeChanged(){
  chartPresetIdx = parseInt(document.getElementById('chart_range').value);
  resetChart();
  updateRangeHint();
}

function updateRangeHint(){
  var p = getPreset();
  document.getElementById('chart_range_hint').textContent =
    'Speichert alle ' + (p[1]>=60000 ? Math.round(p[1]/60000)+'min' : (p[1]/1000)+'s') +
    ' einen Punkt · Puffer: ' + MAX_POINTS + ' Punkte';
}

function resetChart(){
  chartData = [];
  lastChartPushT = 0;
  drawChart();
}

var nfcOnlyMode = false;   // wenn true: Plot nur bei NFC-Schreibvorgang

function nfcOnlyChanged(){
  nfcOnlyMode = document.getElementById('nfc_only_toggle').checked;
  // Toggle-Optik
  document.getElementById('nfc_tog_bg').style.background    = nfcOnlyMode ? '#2563eb' : '#2d3748';
  document.getElementById('nfc_tog_knob').style.left        = nfcOnlyMode ? '21px'    : '3px';
  document.getElementById('nfc_only_hint').textContent      = nfcOnlyMode
    ? 'Ein \u2013 Punkt nur wenn NFC-Tag aktualisiert wurde'
    : 'Aus \u2013 plottet kontinuierlich';
  resetChart();
}

function pushChartPoint(totalG, filamentG){
  if(totalG === null || totalG === undefined) return;
  var now = Date.now();
  // Nur speichern wenn Sample-Intervall abgelaufen
  if(now - lastChartPushT < chartSampleMs()) return;
  lastChartPushT = now;
  // Alte Punkte ausserhalb Zeitfenster entfernen
  var cutoff = now - chartAgeMs();
  while(chartData.length > 0 && chartData[0].t < cutoff) chartData.shift();
  chartData.push({t: now, w: totalG, f: filamentG !== null ? filamentG : 0});
  if(chartData.length > MAX_POINTS) chartData.shift();
}

function drawChart(){
  var canvas = document.getElementById('chartCanvas');
  if(!canvas) return;
  var dpr = window.devicePixelRatio || 1;
  var cssW = canvas.parentElement.clientWidth - 28;
  var cssH = 180;
  canvas.style.width  = cssW + 'px';
  canvas.style.height = cssH + 'px';
  canvas.width  = cssW * dpr;
  canvas.height = cssH * dpr;
  var ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);
  var W = cssW, H = cssH;
  var PAD = {top:14, right:10, bottom:28, left:52};
  var plotW = W - PAD.left - PAD.right;
  var plotH = H - PAD.top  - PAD.bottom;

  // Hintergrund
  ctx.fillStyle = '#0f1117';
  ctx.fillRect(0, 0, W, H);

  // Keine Daten
  if(chartData.length < 2){
    ctx.fillStyle = '#475569';
    ctx.font = '13px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('Warte auf Messpunkte...', W/2, H/2);
    document.getElementById('chart_points').textContent = '0 Messpunkte';
    document.getElementById('chart_min_label').textContent = 'Min: --';
    document.getElementById('chart_max_label').textContent = 'Max: --';
    return;
  }

  // Werte je nach Modus
  var vals = chartData.map(function(d){ return chartMode === 'total' ? d.w : d.f; });
  var rawMin = Math.min.apply(null, vals);
  var rawMax = Math.max.apply(null, vals);
  // Auto-Scale mit etwas Puffer
  var spread = rawMax - rawMin;
  if(spread < 5) spread = 5;
  var yMin = Math.max(0, rawMin - spread * 0.12);
  var yMax = rawMax + spread * 0.12;
  // Schöne runde Achsenwerte
  function niceStep(range, ticks){
    var rough = range / ticks;
    var mag = Math.pow(10, Math.floor(Math.log(rough) / Math.LN10));
    var steps = [1,2,5,10];
    for(var i=0;i<steps.length;i++) if(steps[i]*mag >= rough) return steps[i]*mag;
    return mag*10;
  }
  var step = niceStep(yMax - yMin, 5);
  yMin = Math.floor(yMin / step) * step;
  yMax = Math.ceil(yMax  / step) * step;
  if(yMax === yMin) yMax = yMin + step;

  // Zeitbereich
  var tMin = chartData[0].t;
  var tMax = chartData[chartData.length-1].t;
  if(tMax === tMin) tMax = tMin + 1000;

  // Grid & Y-Achse
  ctx.strokeStyle = '#1e2535';
  ctx.lineWidth = 1;
  ctx.fillStyle = '#64748b';
  ctx.font = '10px sans-serif';
  ctx.textAlign = 'right';
  var nLines = Math.round((yMax - yMin) / step);
  for(var i=0; i<=nLines; i++){
    var yVal = yMin + i * step;
    var yPx  = PAD.top + plotH - ((yVal - yMin) / (yMax - yMin)) * plotH;
    ctx.beginPath();
    ctx.moveTo(PAD.left, yPx);
    ctx.lineTo(PAD.left + plotW, yPx);
    ctx.stroke();
    ctx.fillText(Math.round(yVal) + 'g', PAD.left - 4, yPx + 3);
  }


  // X-Achse Zeitmarken – echte Uhrzeit
  ctx.textAlign='center';ctx.fillStyle='#64748b';var totalMs=tMax-tMin;var xStepMs=totalMs<=120000?10000:totalMs<=600000?60000:totalMs<=3600000?300000:totalMs<=21600000?1800000:3600000;var firstTick=Math.ceil(tMin/xStepMs)*xStepMs;for(var ts=firstTick;ts<=tMax;ts+=xStepMs){var xPx=PAD.left+((ts-tMin)/(tMax-tMin))*plotW;var d=new Date(ts);var hh=d.getHours().toString().padStart(2,'0');var mm=d.getMinutes().toString().padStart(2,'0');ctx.fillText(hh+':'+mm,xPx,H-6);ctx.beginPath();ctx.strokeStyle='#1e2535';ctx.moveTo(xPx,PAD.top);ctx.lineTo(xPx,PAD.top+plotH);ctx.stroke();}

  // Alarm-Linie (nur bei Filament-Modus)
  var alarmG = parseFloat(document.getElementById('alarm_thresh').value) || 0;
  if(chartMode === 'filament' && alarmG > yMin && alarmG < yMax){
    var alarmY = PAD.top + plotH - ((alarmG - yMin) / (yMax - yMin)) * plotH;
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = '#f87171';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(PAD.left, alarmY);
    ctx.lineTo(PAD.left + plotW, alarmY);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = '#f87171';
    ctx.textAlign = 'left';
    ctx.font = '9px sans-serif';
    ctx.fillText('Alarm ' + Math.round(alarmG) + 'g', PAD.left + 2, alarmY - 2);
  }
  ctx.setLineDash([]);

  // Linie zeichnen mit Gradient-Füllung
  ctx.beginPath();
  for(var i=0; i<chartData.length; i++){
    var xPx2 = PAD.left + ((chartData[i].t - tMin) / (tMax - tMin)) * plotW;
    var v    = chartMode === 'total' ? chartData[i].w : chartData[i].f;
    var yPx2 = PAD.top + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
    if(i === 0) ctx.moveTo(xPx2, yPx2);
    else        ctx.lineTo(xPx2, yPx2);
  }
  // Gradient-Füllung unter der Kurve
  var lastX = PAD.left + plotW;
  ctx.lineTo(lastX, PAD.top + plotH);
  ctx.lineTo(PAD.left, PAD.top + plotH);
  ctx.closePath();
  var grad = ctx.createLinearGradient(0, PAD.top, 0, PAD.top + plotH);
  grad.addColorStop(0,   'rgba(52,211,153,0.35)');
  grad.addColorStop(1,   'rgba(52,211,153,0.02)');
  ctx.fillStyle = grad;
  ctx.fill();

  // Linie selbst
  ctx.beginPath();
  for(var i=0; i<chartData.length; i++){
    var xPx2 = PAD.left + ((chartData[i].t - tMin) / (tMax - tMin)) * plotW;
    var v    = chartMode === 'total' ? chartData[i].w : chartData[i].f;
    var yPx2 = PAD.top + plotH - ((v - yMin) / (yMax - yMin)) * plotH;
    if(i === 0) ctx.moveTo(xPx2, yPx2);
    else        ctx.lineTo(xPx2, yPx2);
  }
  ctx.strokeStyle = '#34d399';
  ctx.lineWidth   = 2;
  ctx.lineJoin    = 'round';
  ctx.stroke();

  // Aktueller Wert Dot
  var lastD = chartData[chartData.length-1];
  var lxPx = PAD.left + ((lastD.t - tMin) / (tMax - tMin)) * plotW;
  var lv   = chartMode === 'total' ? lastD.w : lastD.f;
  var lyPx = PAD.top + plotH - ((lv - yMin) / (yMax - yMin)) * plotH;
  ctx.beginPath();
  ctx.arc(lxPx, lyPx, 4, 0, 2*Math.PI);
  ctx.fillStyle = '#34d399';
  ctx.fill();
  ctx.strokeStyle = '#0f1117';
  ctx.lineWidth = 2;
  ctx.stroke();

  // Letzter Wert als Label
  ctx.fillStyle = '#34d399';
  ctx.font = 'bold 11px sans-serif';
  ctx.textAlign = lxPx > plotW*0.8 ? 'right' : 'left';
  ctx.fillText(lv.toFixed(1) + 'g', lxPx + (lxPx > plotW*0.8 ? -7 : 7), lyPx - 5);

  // Achsen-Rahmen
  ctx.strokeStyle = '#2d3748';
  ctx.lineWidth = 1;
  ctx.strokeRect(PAD.left, PAD.top, plotW, plotH);

  // Meta-Leiste
  document.getElementById('chart_min_label').textContent = 'Min: ' + Math.min.apply(null,vals).toFixed(1) + 'g';
  document.getElementById('chart_max_label').textContent = 'Max: ' + Math.max.apply(null,vals).toFixed(1) + 'g';
  document.getElementById('chart_points').textContent    = chartData.length + ' Punkte';
}

// ============================================================
// ALLGEMEINE FUNKTIONEN
// ============================================================
function setAutoThr(){
  var v=document.getElementById('auto_thr').value;
  fetch('/action?a=set_auto_thr&v='+v)
  .then(function(r){return r.json();})
  .then(function(d){showStatus(d.msg,d.ok);});
}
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
    if(a==='tare') resetChart();   // <-- Graph bei Tara zurücksetzen
    if(a==='clear_log'){
      fetch('/logdata').then(function(r){return r.json();}).then(function(d){
        document.getElementById('loglist').innerHTML=d.html;
      });
    }
    setTimeout(refreshWeight,400);
  }).catch(function(e){showStatus('Fehler: '+e,false);});
}
function refreshWeight(){
  fetch('/weight').then(function(r){return r.json();}).then(function(d){
    if(d.weight!==null){
      document.getElementById('weight').textContent=d.weight.toFixed(1);
      var fil = d.filament !== null ? d.filament : null;
      if(fil!==null) document.getElementById('filament').textContent=fil.toFixed(1);
      // Chart: im NFC-only-Modus nur plotten wenn Tag gerade beschrieben wurde
      if(!nfcOnlyMode || d.nfc_event){
        pushChartPoint(d.weight, fil);
        drawChart();
      }
      // Kurzer visueller Blitz im NFC-only-Modus als Bestätigung
      if(nfcOnlyMode && d.nfc_event){
        var tog = document.getElementById('nfc_tog_bg');
        tog.style.background = '#34d399';
        setTimeout(function(){ tog.style.background = '#2563eb'; }, 600);
      }
    }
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
  fetch('/action?a=alarm&g='+g).then(function(r){return r.json();}).then(function(d){
    showStatus(d.msg,d.ok);
    drawChart(); // Alarmlinie neu zeichnen
  });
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
function refreshLog(){
  fetch('/logdata').then(function(r){return r.json();}).then(function(d){
    document.getElementById('loglist').innerHTML=d.html;
  }).catch(function(){});
}

// Chart bei Fenstergrößenänderung neu zeichnen
window.addEventListener('resize', drawChart);
updateRangeHint();
drawChart();

setInterval(refreshWeight, 1500);
setInterval(refreshLog,    5000);
</script>
</body>
</html>
"""

# Bekannte Platzhalter – nur diese ersetzen (JS/CSS { } unberuehrt)
_REPL_KEYS = ("{MATERIAL_OPTIONS}","{WEIGHT}","{FILAMENT}","{SPOOL}","{PCT}","{REMAINING}",
              "{ALARM_CLASS}","{TAG_INFO}","{TAG_BRAND}","{TAG_COLOR_HEX}","{TAG_COLOR_NAME}",
              "{NOZZLE_MIN}","{NOZZLE_MAX}","{BED_MIN}","{BED_MAX}","{DIAMETER}","{FULL_WEIGHT}",
              "{LOG_HTML}","{ALARM}","{CAL_STATUS}","{CAL_COLOR}","{CAL_FACTOR}","{UPTIME}","{AUTO_THR}","{VERSION}")

def build_repl():
    """Nur Werte berechnen, Dict zurueckgeben. Kein grosser String im RAM."""
    gc.collect()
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
    td = current_tag_data or {}
    tag_info = "Kein Tag gelesen - ICODE SLIX/SLIX2 Tag auflegen und 'Tag lesen' druecken"
    if td:
        tag_info = "{} {} {} | {}g gesamt | {}g Rest | Nozzle {}-{}C | Bett {}-{}C".format(
            td.get("brand",""), td.get("material",""), td.get("color_name",""),
            td.get("weight",0), td.get("remaining_weight",0),
            td.get("nozzle_min",""), td.get("nozzle_max",""),
            td.get("bed_min",""), td.get("bed_max",""))
    cal_ok = abs(scale.get_scale() - 1.0) > 0.01
    cal_status = "Kalibriert (Faktor: {:.2f})".format(scale.get_scale()) if cal_ok else "Nicht kalibriert - bitte kalibrieren!"
    cal_color  = "#34d399" if cal_ok else "#f87171"
    return {
        "{MATERIAL_OPTIONS}": MATERIAL_OPTIONS,
        "{WEIGHT}":     "{:.1f}".format(w) if w is not None else "--",
        "{FILAMENT}":   "{:.1f}".format(filament) if filament is not None else "--",
        "{SPOOL}":      "{:.0f}".format(spool_weight_g),
        "{PCT}":        pct,
        "{REMAINING}":  remaining,
        "{ALARM_CLASS}": alarm_class,
        "{TAG_INFO}":   tag_info,
        "{TAG_BRAND}":  td.get("brand",""),
        "{TAG_COLOR_HEX}":  td.get("color","#ffffff"),
        "{TAG_COLOR_NAME}": td.get("color_name",""),
        "{NOZZLE_MIN}": str(td.get("nozzle_min", 200)),
        "{NOZZLE_MAX}": str(td.get("nozzle_max", 220)),
        "{BED_MIN}":    str(td.get("bed_min", 50)),
        "{BED_MAX}":    str(td.get("bed_max", 60)),
        "{DIAMETER}":   str(td.get("diameter", 1.75)),
        "{FULL_WEIGHT}": str(td.get("weight", "")),
        "{LOG_HTML}":   '<div style="color:#475569;font-size:0.78rem">Lade...</div>',
        "{ALARM}":      str(alarm_threshold),
        "{CAL_STATUS}": cal_status,
        "{CAL_COLOR}":  cal_color,
        "{CAL_FACTOR}": "{:.2f}".format(scale.get_scale()),
        "{UPTIME}":     get_uptime(),
        "{AUTO_THR}":   str(auto_update_threshold_g),
        "{VERSION}":    FW_VERSION,
    }

def stream_html(c, repl):
    """HTML aus Template streamen, nur bekannte Platzhalter ersetzen. Schnell + wenig RAM."""
    c.settimeout(20)
    c.sendall("HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=UTF-8\r\n"
              "Connection: close\r\n"
              "Cache-Control: no-store, no-cache, must-revalidate\r\n\r\n")
    CHUNK = 512
    pos = 0
    html = HTML
    n = len(html)
    while pos < n:
        i = html.find("{", pos)
        if i < 0:
            while pos < n:
                end = min(pos + CHUNK, n)
                c.sendall(html[pos:end])
                pos = end
            break
        while pos < i:
            end = min(pos + CHUNK, i)
            c.sendall(html[pos:end])
            pos = end
        j = html.find("}", i)
        if j < 0:
            c.sendall(html[i:])
            break
        key = html[i:j+1]
        if key in _REPL_KEYS:
            c.sendall(repl[key])
        else:
            c.sendall(key)
        pos = j + 1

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
              "Connection: close\r\n"
              "Cache-Control: no-store, no-cache, must-revalidate\r\n\r\n")
    for i in range(0, len(html), 512):
        c.sendall(html[i:i+512])

# ================= ACTION HANDLER =================
def handle_action(c, req):
    global spool_weight_g, alarm_threshold, current_tag_data, last_written_consumed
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
        print("[LOG] Einträge nach clear:", len(log_entries))
        print("[LOG] Datei gespeichert")
        json_resp(c, {"ok": True, "msg": "Log geloescht"})

    elif a == "nfc_read":
        uid, data = read_tag(nfc)
        if data is None:
            json_resp(c, {"ok": False, "msg": "Kein OpenPrintTag gefunden - ICODE SLIX/SLIX2 auflegen!"}); return
        current_tag_data = data
        last_written_consumed = None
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
        nfc_write_event = True   # Trigger immer – auch bei Fehler
        if ok:
            current_tag_data["consumed_weight"] = int(consumed)
            current_tag_data["remaining_weight"] = max(0, full_w - int(consumed))
            json_resp(c, {"ok": True, "msg": "Verbrauch aktualisiert: {:.0f}g verbraucht".format(consumed)})
        else:
            json_resp(c, {"ok": False, "msg": "Update fehlgeschlagen"})
            
    elif a == "set_auto_thr":
        global auto_update_threshold_g
        try:
            auto_update_threshold_g = int(get_param(req, "v"))
            json_resp(c, {"ok": True, "msg": "Auto-Schwellwert: {}g".format(auto_update_threshold_g)})
        except:
            json_resp(c, {"ok": False, "msg": "Ungueltig"})
            
    else:
        json_resp(c, {"ok": False, "msg": "Unbekannt: " + a})

def handle_weight(c):
    global nfc_write_event
    w = cached_weight
    filament = max(0, w - spool_weight_g) if w is not None and spool_weight_g > 0 else None
    evt = nfc_write_event
    nfc_write_event = False   # einmal liefern, dann zurücksetzen
    json_resp(c, {"weight":   round(w,1) if w else None,
                  "filament": round(filament,1) if filament is not None else None,
                  "nfc_event": evt})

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
last_ram_print = utime.ticks_ms()
try:
    while True:
        wdt.feed()
        # RAM alle 5s in Konsole
        if utime.ticks_diff(utime.ticks_ms(), last_ram_print) > 5000:
            last_ram_print = utime.ticks_ms()
            alloc = gc.mem_alloc()
            free = gc.mem_free()
            total = alloc + free
            print("[RAM] used: %d / max: %d (free: %d)" % (alloc, total, free))
        new_weight = scale.get_grams(3)
        if new_weight is not None:
            cached_weight = _median_push(new_weight)        
        
        # Alarm alle 10s
        if utime.ticks_diff(utime.ticks_ms(), last_alarm_check) > 10000:
            last_alarm_check = utime.ticks_ms()
            if scale.get_scale() != 1.0 and spool_weight_g > 0:
                if cached_weight is not None and 0 < (cached_weight - spool_weight_g) < alarm_threshold:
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
            elif "GET /icon_waage9.png" in req:
                try:
                    with open("icon_waage9.png", "rb") as f:
                        img = f.read()
                    c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\n"
                              b"Connection: close\r\n\r\n")
                    c.sendall(img)
                except:
                    c.sendall(b"HTTP/1.1 404 Not Found\r\n\r\n")
            elif "GET /logdata" in req:
                log_html = "".join(
                    '<div class="log-entry">{} <b>{}g</b> {}</div>'.format(
                        e.get("ts",""), e.get("g",""), e.get("note",""))
                    for e in reversed(log_entries[-20:])
                ) or '<div style="color:#475569;font-size:0.78rem">Noch keine Messungen</div>'
                json_resp(c, {"html": log_html})                    
            elif "GET /" in req:
                stream_html(c, build_repl())
        except:
            pass
        finally:
            if c:
                try: c.close()
                except: pass

        gc.collect()
        auto_update_nfc_weight()
        check_chart_trigger()
        utime.sleep_ms(100)
        
except KeyboardInterrupt:
    print("[SYSTEM] Manuell beendet")
    
except Exception as e:
    print("[SYSTEM] Fehler:", e)
    
finally:    
    np[0] = (5, 0, 0)
    np.write()