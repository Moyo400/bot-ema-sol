# -*- coding: utf-8 -*-
import hashlib
import hmac
import base64
import json
import time
import threading
import os
import requests
import pandas as pd
from datetime import datetime
from flask import Flask, jsonify, Response, request as freq

# ── Config ────────────────────────────────────────────
PUERTO         = int(os.environ.get("PORT", 8765))
API_KEY        = os.environ.get("BITGET_API_KEY", "").strip()
API_SECRET     = os.environ.get("BITGET_SECRET", "").strip()
API_PASS       = os.environ.get("BITGET_PASSWORD", "").strip()
MODO_REAL      = os.environ.get("MODO_REAL", "false").strip().lower() == "true"
BASE_URL       = "https://api.bitget.com"
SYMBOL         = "SOLUSDT"
PRODUCT_TYPE   = "usdt-futures"
CAPITAL_INICIO = 100.0 # Capital inicial para el bot
APALANCAMIENTO = 3     # Apalancamiento para las operaciones
TAMANO_OPERACION_PCT = 0.10 # 10% del capital disponible para cada operación (0.10 = 10%)
TP_PCT         = 0.02   # Take Profit: 2.0% de ganancia sobre el precio de entrada
SL_PCT         = 0.01   # Stop Loss: 1.0% de pérdida sobre el precio de entrada
EMA_RAPIDA     = 10     # Periodo de la EMA rápida
EMA_LENTA      = 30     # Periodo de la EMA lenta
TF_VELAS       = "15m"  # Temporalidad de las velas para el cálculo de EMA
ESTADO_FILE    = "estado_ema.json" # Archivo de estado diferente para este bot

# ── Firma Bitget v2 (sin cambios, es genérico) ───────────────────────────────────
def _sign(ts, method, path, body=""):
    msg = ts + method.upper() + path + body
    h   = hmac.new(API_SECRET.encode(), msg.encode(), hashlib.sha256)
    return base64.b64encode(h.digest()).decode()

def _headers(method, path, body=""):
    ts = str(int(time.time() * 1000))
    return {
        "ACCESS-KEY":        API_KEY,
        "ACCESS-SIGN":       _sign(ts, method, path, body),
        "ACCESS-TIMESTAMP":  ts,
        "ACCESS-PASSPHRASE": API_PASS,
        "Content-Type":      "application/json",
        "locale":            "en-US",
    }

def _get(path, params=None):
    qs  = ("?" + "&".join(f"{k}={v}" for k,v in params.items())) if params else ""
    url = BASE_URL + path + qs
    r   = requests.get(url, headers=_headers("GET", path + qs), timeout=10)
    return r.json()

def _post(path, data):
    body = json.dumps(data, separators=(",", ":"))
    url  = BASE_URL + path
    r    = requests.post(url, headers=_headers("POST", path, body), data=body, timeout=10)
    return r.json()

# ── Test conexion (sin cambios) ─────────────────────────────────────
def test_api():
    if not API_KEY or not API_SECRET or not API_PASS:
        return False, "Faltan API keys"
    try:
        d = _get("/api/v2/mix/account/accounts", {"productType": PRODUCT_TYPE})
        if d.get("code") == "00000":
            return True, "API conectada"
        return False, f"{d.get('msg')} ({d.get('code')})"
    except Exception as e:
        return False, str(e)

# ── Ordenes ───────────────────────────────────────────
def place_order(side, trade_side, size):
    if not MODO_REAL:
        return True, f"PAPER_{side}_{trade_side}"
    try:
        d = _post("/api/v2/mix/order/place-order", {
            "symbol":      SYMBOL,
            "productType": PRODUCT_TYPE,
            "marginMode":  "isolated",
            "marginCoin":  "USDT",
            "size":        str(round(size, 4)),
            "side":        side,
            "tradeSide":   trade_side,
            "orderType":   "market", # Siempre órdenes a mercado
        })
        if d.get("code") == "00000":
            return True, d["data"]["orderId"]
        return False, f"{d.get('msg')} ({d.get('code')})"
    except Exception as e:
        return False, str(e)

def get_balance():
    try:
        d = _get("/api/v2/mix/account/account", {
            "symbol":      SYMBOL,
            "productType": PRODUCT_TYPE,
            "marginCoin":  "USDT",
        })
        if d.get("code") == "00000":
            return float(d["data"]["available"])
    except: pass
    return None

def set_leverage():
    try:
        _post("/api/v2/mix/account/set-leverage", {
            "symbol":      SYMBOL,
            "productType": PRODUCT_TYPE,
            "marginCoin":  "USDT",
            "leverage":    str(APALANCAMIENTO),
            "holdSide":    "long", # Asumimos long por defecto, se ajusta con cada operación
        })
        _post("/api/v2/mix/account/set-leverage", {
            "symbol":      SYMBOL,
            "productType": PRODUCT_TYPE,
            "marginCoin":  "USDT",
            "leverage":    str(APALANCAMIENTO),
            "holdSide":    "short", # Y también para short
        })
    except: pass

def get_open_positions():
    try:
        d = _get("/api/v2/mix/position/all-fhc-position", {
            "productType": PRODUCT_TYPE,
            "symbol": SYMBOL,
        })
        if d.get("code") == "00000":
            positions = d["data"]
            # Filtramos solo la posición para el SYMBOL y marginCoin USDT
            for p in positions:
                if p["symbol"] == SYMBOL and p["marginCoin"] == "USDT":
                    # Si hay una posición abierta, regresamos los detalles
                    if float(p["total"]) > 0: # 'total' es el tamaño de la posición
                        return {
                            "symbol": SYMBOL,
                            "side": p["holdSide"], # 'long' o 'short'
                            "size": float(p["total"]),
                            "entryPrice": float(p["averageOpenPrice"]),
                            "leverage": float(p["leverage"]),
                        }
            return None # No hay posición abierta para el SYMBOL
    except Exception as e:
        log(f"ERROR al obtener posiciones abiertas: {e}")
    return None

def close_position(position_side, size):
    if not MODO_REAL:
        return True, f"PAPER_CLOSE_{position_side}"
    try:
        trade_side = "closeLong" if position_side == "long" else "closeShort"
        d = _post("/api/v2/mix/order/place-order", {
            "symbol":      SYMBOL,
            "productType": PRODUCT_TYPE,
            "marginMode":  "isolated",
            "marginCoin":  "USDT",
            "size":        str(round(size, 4)),
            "side":        "sell" if position_side == "long" else "buy", # Opuesto a la posición
            "tradeSide":   trade_side,
            "orderType":   "market",
        })
        if d.get("code") == "00000":
            return True, d["data"]["orderId"]
        return False, f"{d.get('msg')} ({d.get('code')})"
    except Exception as e:
        return False, str(e)


# ── Precio (sin cambios) ────────────────────────────────────────────
def get_precio():
    fuentes = [
        lambda: float(requests.get(f"{BASE_URL}/api/v2/mix/market/ticker?symbol={SYMBOL}&productType={PRODUCT_TYPE}", timeout=5).json()["data"][0]["lastPr"]),
        lambda: float(requests.get(f"{BASE_URL}/api/spot/v1/market/ticker?symbol=SOLUSDT_SPBL", timeout=5).json()["data"]["close"]),
        lambda: float(requests.get("https://api.coingecko.com/api/v3/simple/price?ids=solana&vs_currencies=usd", timeout=8).json()["solana"]["usd"]),
        lambda: float(requests.get("https://api.kraken.com/0/public/Ticker?pair=SOLUSD", timeout=5).json()["result"]["SOLUSD"]["c"][0]),
    ]
    for f in fuentes:
        try:
            p = f()
            if p > 0: return p
        except: pass
    return 0.0

def get_velas(tf="15m", limit=200): # Usamos TF_VELAS por defecto aquí
    tf_map = {"1m":"1m","5m":"5m","15m":"15m","1h":"1H","4h":"4H"}
    try:
        d = requests.get(f"{BASE_URL}/api/v2/mix/market/candles", params={
            "symbol": SYMBOL, "productType": PRODUCT_TYPE,
            "granularity": tf_map.get(tf,"1m"), "limit": str(limit)
        }, timeout=8).json()
        data = d.get("data", [])
        if data:
            return [{"t":int(x[0]),"o":float(x[1]),"h":float(x[2]),"l":float(x[3]),"c":float(x[4])} for x in data]
    except: pass
    try:
        tf_kr = {"1m":1,"5m":5,"15m":15,"1h":60,"4h":240}
        d = requests.get(f"https://api.kraken.com/0/public/OHLC?pair=SOLUSD&interval={tf_kr.get(tf,1)}&count={limit}", timeout=8).json()
        return [{"t":int(x[0])*1000,"o":float(x[1]),"h":float(x[2]),"l":float(x[3]),"c":float(x[4])} for x in d["result"]["SOLUSD"]]
    except: pass
    return []

# ── Indicadores Técnicos ────────────────────────────────────────────
def calculate_ema(closes, period):
    return closes.ewm(span=period, adjust=False).mean()

# ── Estado ────────────────────────────────────────────
def estado_nuevo():
    return {
        "precio":0.0,"precio_max":0.0,"precio_min":9999999.0,
        "capital":CAPITAL_INICIO,"capital_inicio":CAPITAL_INICIO,
        "ganancia_total":0.0,"ganancia_hoy":0.0,"comisiones_total":0.0,
        "posicion_abierta":None, # {"side": "long/short", "size": X, "entryPrice": Y, "tp_price": Z, "sl_price": W}
        "operaciones":[],"log":[],"marcas":[],
        "ema_rapida":0.0,"ema_lenta":0.0,"tendencia":"NEUTRAL",
        "ops_total":0,"ops_hoy":0,"ops_ganadoras":0,
        "inicio_ts":datetime.now().isoformat(),
        "inicio_ms":int(datetime.now().timestamp()*1000),
        "motivo":"Iniciando...","apalancamiento":APALANCAMIENTO,
        "modo":"REAL x3" if MODO_REAL else "PAPER x3","modo_real":MODO_REAL,"api_ok":False,
    }

def cargar_estado():
    try:
        if os.path.exists(ESTADO_FILE):
            s = json.load(open(ESTADO_FILE))
            b = estado_nuevo()
            b.update(s)
            b["log"]=[]; b["modo"]="REAL x3" if MODO_REAL else "PAPER x3"
            b["modo_real"]=MODO_REAL; b["api_ok"]=False
            return b
    except: pass
    return estado_nuevo()

def guardar():
    try:
        json.dump({k:v for k,v in estado.items() if k!="log"}, open(ESTADO_FILE,"w"))
    except: pass

estado = cargar_estado()

# ── Flask (adaptado a la nueva estrategia) ─────────────────────────────────────────────
app = Flask(__name__)

@app.route("/")
def index(): return Response(HTML, mimetype="text/html")

@app.route("/estado")
def get_estado():
    # Calcular P/L no realizado para la posición abierta si existe
    if estado["posicion_abierta"]:
        pos = estado["posicion_abierta"]
        precio_actual = estado["precio"]
        if pos["side"] == "long":
            estado["posicion_abierta"]["unrealized_pnl"] = (precio_actual - pos["entryPrice"]) * pos["size"] * pos["leverage"]
        elif pos["side"] == "short":
            estado["posicion_abierta"]["unrealized_pnl"] = (pos["entryPrice"] - precio_actual) * pos["size"] * pos["leverage"]
    else:
        if "unrealized_pnl" in estado.get("posicion_abierta", {}):
             del estado["posicion_abierta"]["unrealized_pnl"] # Limpiar si no hay posición

    return jsonify(estado)

@app.route("/velas")
def get_velas_route():
    return jsonify(get_velas(freq.args.get("tf",TF_VELAS), 300)) # Usa TF_VELAS por defecto

def log(msg):
    linea = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(linea)
    estado["log"].insert(0,linea)
    if len(estado["log"])>200: estado["log"].pop()

# ── HTML (adaptado a la nueva estrategia) ──────────────────────────────────────────────
HTML = r"""<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8"><title>SOL EMA Bot</title>
<script src="https://unpkg.com/lightweight-charts@4.1.1/dist/lightweight-charts.standalone.production.js"></script>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0a0a0f;color:#e8e8f0;font-family:monospace;padding:14px;font-size:13px}
.top{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:12px;flex-wrap:wrap;gap:8px}
.title{font-size:17px;font-weight:bold;letter-spacing:2px}.title span{color:#7c4dff}
.sub{font-size:10px;color:#ff9100;margin-top:3px}
.inf{display:flex;gap:14px;font-size:11px;color:#606080;margin-top:4px;flex-wrap:wrap}
.inf b{color:#ffd740}
.live{display:flex;align-items:center;gap:6px;font-size:11px}
.dot{width:8px;height:8px;border-radius:50%;animation:blink 1s infinite}
@keyframes blink{0%,100%{opacity:1}50%{opacity:.2}}
.cards{display:grid;grid-template-columns:repeat(8,1fr);gap:8px;margin-bottom:10px}
.card{background:#111118;border:1px solid #2a2a3a;border-radius:8px;padding:10px 12px}
.cl{font-size:9px;letter-spacing:2px;color:#606080;text-transform:uppercase;margin-bottom:4px}
.cv{font-size:17px;font-weight:bold;line-height:1.1}
.cs{font-size:10px;color:#606080;margin-top:3px}
.g{color:#00e676}.r{color:#ff1744}.y{color:#ffd740}.b{color:#40c4ff}.p{color:#7c4dff}.o{color:#ff9100}.m{color:#606080}
.sbar{background:#111118;border:1px solid #2a2a3a;border-radius:8px;padding:9px 14px;margin-bottom:10px;display:flex;align-items:center;gap:10px}
.cw{background:#111118;border:1px solid #2a2a3a;border-radius:8px;padding:12px;margin-bottom:10px}
.ch{display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;flex-wrap:wrap;gap:6px}
.ct{font-size:10px;letter-spacing:2px;color:#606080;text-transform:uppercase}
.tfs{display:flex;gap:5px}
.tb{background:#1a1a24;border:1px solid #2a2a3a;color:#606080;padding:3px 9px;border-radius:4px;cursor:pointer;font-size:11px;font-family:monospace}
.tb:hover,.tb.active{background:#7c4dff;border-color:#7c4dff;color:#fff}
#chart{width:100%;height:280px}
.mid{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-bottom:10px}
.box{background:#111118;border:1px solid #2a2a3a;border-radius:8px;padding:12px}
.bt{font-size:10px;letter-spacing:2px;color:#606080;text-transform:uppercase;margin-bottom:10px}
.gv{display:flex;flex-direction:column;gap:3px}
.gl{display:flex;align-items:center;gap:8px;font-size:11px;padding:4px 8px;border-radius:4px;background:#1a1a24}
.gp{width:70px;color:#606080}
.gb{flex:1;height:6px;background:#2a2a3a;border-radius:3px;overflow:hidden}
.gbf{height:100%;border-radius:3px;background:#7c4dff}
.glb{font-size:10px;width:60px;text-align:right}
.ir{display:flex;align-items:center;padding:6px 0;border-bottom:1px solid #2a2a3a}
.ir:last-child{border-bottom:none}
.il{color:#606080;width:150px;font-size:11px}
.iv{text-align:right;font-size:11px;flex:1}
.bot{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.sb{background:#111118;border:1px solid #2a2a3a;border-radius:8px;padding:12px;max-height:240px;overflow-y:auto}
.st{font-size:10px;letter-spacing:2px;color:#606080;text-transform:uppercase;margin-bottom:8px}
.ll{font-size:10px;padding:3px 0;border-bottom:1px solid rgba(42,42,58,.3);color:#9090b0;line-height:1.5}
.ll:last-child{border-bottom:none}
.or{display:grid;grid-template-columns:50px 80px 40px 1fr 65px 75px;gap:5px;font-size:10px;padding:4px 0;border-bottom:1px solid rgba(42,42,58,.3);align-items:center}
.or:last-child{border-bottom:none}
.br{background:rgba(255,23,68,.15);color:#ff1744;border:1px solid rgba(255,23,68,.3);padding:2px 10px;border-radius:4px;font-size:11px;font-weight:bold}
.bp{background:rgba(64,196,255,.15);color:#40c4ff;border:1px solid rgba(64,196,255,.3);padding:2px 10px;border-radius:4px;font-size:11px;font-weight:bold}
::-webkit-scrollbar{width:3px}::-webkit-scrollbar-track{background:#1a1a24}::-webkit-scrollbar-thumb{background:#2a2a3a;border-radius:2px}
@media(max-width:1100px){.cards{grid-template-columns:repeat(4,1fr)}.mid,.bot{grid-template-columns:1fr}}
</style>
</head>
<body>
<div class="top">
  <div>
    <div class="title">SOL/<span>USDT</span> EMA BOT <span id="mbadge" class="bp">PAPER x3</span> <span style="font-size:11px;color:#606080">via Bitget</span></div>
    <div class="sub">EMA Cross (10/30) | SL 1.0% / TP 2.0% | x3 apalancamiento</div>
    <div class="inf"><div>Activo: <b id="upt">00:00:00</b></div><div>Ops hoy: <b id="oh">0</b></div><div>Total: <b id="ot">0</b></div><div>Ganadoras: <b id="og" class="g">0</b></div><div>Max: <b id="pmx" class="g">-</b></div><div>Min: <b id="pmn" class="r">-</b></div></div>
  </div>
  <div class="live"><div class="dot" id="ld" style="background:#ffd740"></div><span id="lt" style="color:#ffd740">Conectando...</span></div>
</div>
<div class="cards">
  <div class="card"><div class="cl">Precio SOL</div><div class="cv b" id="pr">-</div><div class="cs">USDT ahora</div></div>
  <div class="card"><div class="cl">Capital</div><div class="cv" id="cap">-</div><div class="cs" id="cpct">-</div></div>
  <div class="card"><div class="cl">Ganancia total</div><div class="cv" id="gt">-</div><div class="cs" id="gtp">-</div></div>
  <div class="card"><div class="cl">Ganancia hoy</div><div class="cv" id="gh">-</div><div class="cs">sesion</div></div>
  <div class="card"><div class="cl">Comisiones</div><div class="cv o" id="com">-</div><div class="cs">pagadas</div></div>
  <div class="card"><div class="cl">Neto real</div><div class="cv" id="net">-</div><div class="cs">gan - com.</div></div>
  <div class="card"><div class="cl">EMA Fast</div><div class="cv p" id="emaf">-</div><div class="cs">10 periodos</div></div>
  <div class="card"><div class="cl">EMA Slow</div><div class="cv o" id="emas">-</div><div class="cs">30 periodos</div></div>
</div>
<div class="sbar"><div class="dot" id="sd" style="background:#ffd740;width:10px;height:10px;border-radius:50%;flex-shrink:0;animation:none"></div><div style="flex:1;font-size:12px" id="st">Iniciando...</div><div style="font-size:10px;color:#606080" id="sti">-</div></div>
<div class="cw">
  <div class="ch">
    <div class="ct">SOL/USDT — Tiempo real <span style="color:#00e676;font-size:10px" id="wss">● conectando</span></div>
    <div class="tfs">
      <button class="tb active" onclick="ctf('15m')">15m</button>
      <button class="tb" onclick="ctf('1h')">1h</button>
      <button class="tb" onclick="ctf('4h')">4h</button>
    </div>
  </div>
  <div id="chart"></div>
</div>
<div class="mid">
  <div class="box"><div class="bt">Posicion Abierta</div><div class="gv" id="gviz">
    <div class="m" id="pos-status">No hay posicion abierta</div>
    <div id="pos-details" style="display:none;">
      <div class="ir"><span class="il">Tipo</span><span class="iv" id="pos-side"></span></div>
      <div class="ir"><span class="il">Tamano</span><span class="iv" id="pos-size"></span></div>
      <div class="ir"><span class="il">Entrada</span><span class="iv" id="pos-entry"></span></div>
      <div class="ir"><span class="il">TP</span><span class="iv g" id="pos-tp"></span></div>
      <div class="ir"><span class="il">SL</span><span class="iv r" id="pos-sl"></span></div>
      <div class="ir"><span class="il">P/L No Realizado</span><span class="iv" id="pos-pnl"></span></div>
    </div>
  </div></div>
  <div class="box">
    <div class="bt">Estadisticas</div>
    <div class="ir"><span class="il">Capital inicial</span><span class="iv m" id="sci">-</span></div>
    <div class="ir"><span class="il">Capital efectivo (x3)</span><span class="iv b" id="sce">-</span></div>
    <div class="ir"><span class="il">TP por operacion</span><span class="iv g">2.0%</span></div>
    <div class="ir"><span class="il">SL por operacion</span><span class="iv r">1.0%</span></div>
    <div class="ir"><span class="il">Win rate</span><span class="iv" id="swr">-</span></div>
    <div class="ir"><span class="il">Tendencia (EMA)</span><span class="iv" id="ste">-</span></div>
    <div class="ir"><span class="il">API</span><span class="iv" id="sapi">-</span></div>
  </div>
</div>
<div class="bot">
  <div class="sb"><div class="st">Log</div><div id="log"></div></div>
  <div class="sb"><div class="st">Operaciones</div><div id="ops"><div class="m">Sin operaciones</div></div></div>
</div>
<script>
let chart,candles,emaFast,emaSlow,gl=[],tf="15m",uLog=[],iTs=null,uM=0,ws=null,im=null;
function ic(){
  const el=document.getElementById("chart");
  chart=LightweightCharts.createChart(el,{width:el.offsetWidth,height:280,layout:{background:{color:"#111118"},textColor:"#9090b0"},grid:{vertLines:{color:"#1a1a24"},horzLines:{color:"#1a1a24"}},crosshair:{mode:LightweightCharts.CrosshairMode.Normal},timeScale:{borderColor:"#2a2a3a",timeVisible:true,secondsVisible:true},rightPriceScale:{borderColor:"#2a2a3a"}});
  candles=chart.addCandlestickSeries({upColor:"#00e676",downColor:"#ff1744",borderUpColor:"#00e676",borderDownColor:"#ff1744",wickUpColor:"#00e676",wickDownColor:"#ff1744"});
  emaFast=chart.addLineSeries({color:"#7c4dff",lineWidth:1,lineStyle:0}); // Solid line
  emaSlow=chart.addLineSeries({color:"#ff9100",lineWidth:1,lineStyle:0}); // Solid line
  window.addEventListener("resize",()=>chart.applyOptions({width:el.offsetWidth}));
}
function dg(pos){gl.forEach(l=>{try{candles.removePriceLine(l);}catch(e){}});gl=[];
    if(!pos)return;
    const entryLine=candles.createPriceLine({price:pos.entryPrice,color:"#40c4ff",lineWidth:1,lineStyle:LightweightCharts.LineStyle.Solid,axisLabelVisible:true,title:"ENTRADA"});
    gl.push(entryLine);
    const tpLine=candles.createPriceLine({price:pos.tp_price,color:"#00e676",lineWidth:1,lineStyle:LightweightCharts.LineStyle.Dashed,axisLabelVisible:true,title:"TP"});
    gl.push(tpLine);
    const slLine=candles.createPriceLine({price:pos.sl_price,color:"#ff1744",lineWidth:1,lineStyle:LightweightCharts.LineStyle.Dashed,axisLabelVisible:true,title:"SL"});
    gl.push(slLine);
}
function ts(t){return t==="1m"?60:t==="5m"?300:t==="15m"?900:t==="1h"?3600:14400;}
function ctf(t){tf=t;document.querySelectorAll(".tb").forEach(b=>b.classList.toggle("active",b.textContent===t));if(ws){ws.close();ws=null;}lv(t);}
async function lv(t){
  try{
    const v=await fetch("/velas?tf="+t).then(r=>r.json());
    if(!v||v.length<2)return;
    candles.setData(v.map(x=>({time:x.t/1000,open:x.o,high:x.h,low:x.l,close:x.c})));
    // Calcular EMAs para el gráfico (cliente)
    const closes = v.map(x=>x.c);
    const emaFastData = [];
    const emaSlowData = [];
    for(let i=0; i<v.length; i++){
        if(i >= 9) { // EMA 10 requiere 10 puntos
            const slice = closes.slice(0, i + 1);
            const df = new DataFrame(slice.map((c,idx)=>({idx:idx,close:c}))); // Convertir a un formato que Pandas pueda usar
            const ema10 = df['close'].ewm(span=10, adjust=false).mean().iloc[i];
            emaFastData.push({time: v[i].t / 1000, value: ema10});
        }
        if(i >= 29) { // EMA 30 requiere 30 puntos
            const slice = closes.slice(0, i + 1);
            const df = new DataFrame(slice.map((c,idx)=>({idx:idx,close:c})));
            const ema30 = df['close'].ewm(span=30, adjust=false).mean().iloc[i];
            emaSlowData.push({time: v[i].t / 1000, value: ema30});
        }
    }
    emaFast.setData(emaFastData);
    emaSlow.setData(emaSlowData);

    if(im){const s=ts(t);chart.timeScale().setVisibleRange({from:Math.floor(im/1000)-(s*10),to:Math.floor(Date.now()/1000)+(s*5)});}else chart.timeScale().fitContent();
    const wi=t==="4h"?"4h":t==="1h"?"1h":t==="15m"?"15m":t==="5m"?"5m":"1m";
    ws=new WebSocket(`wss://stream.binance.com:9443/ws/solusdt@kline_${wi}`);
    ws.onopen=()=>{document.getElementById("wss").textContent="● en vivo";document.getElementById("wss").style.color="#00e676";};
    ws.onmessage=(e)=>{const k=JSON.parse(e.data).k;
      const newCandle = {time:k.t/1000,open:parseFloat(k.o),high:parseFloat(k.h),low:parseFloat(k.l),close:parseFloat(k.c)};
      candles.update(newCandle);
      // Logic for EMA update is complex for client-side, better rely on backend for full data
      // For simplicity, we'll update once the backend pushes new state (every 2s)
    };
    ws.onclose=()=>{document.getElementById("wss").textContent="● reconectando";setTimeout(()=>{if(tf===t)lv(t);},3000);};
  }catch(e){}
}
// Placeholder for DataFrame if not available in browser context, adjust if needed
function DataFrame(data) {
    this.data = data;
    this['close'] = {
        ewm: function(options) {
            let alpha = 2 / (options.span + 1);
            let ewmValues = [];
            let currentEWM = null;
            for (let i = 0; i < this.data.length; i++) {
                let closePrice = this.data[i].close;
                if (currentEWM === null) {
                    currentEWM = closePrice;
                } else {
                    currentEWM = (closePrice * alpha) + (currentEWM * (1 - alpha));
                }
                ewmValues.push(currentEWM);
            }
            return {
                mean: function() { return {iloc: function(idx) { return ewmValues[idx]; }} }
            };
        },
        iloc: function(idx) { return this.data[idx].close; } // Simular iloc para acceder a 'close' si fuera un Series
    };
}


setInterval(()=>{if(!iTs)return;const s=Math.floor((Date.now()-iTs)/1000);document.getElementById("upt").textContent=String(Math.floor(s/3600)).padStart(2,"0")+":"+String(Math.floor((s%3600)/60)).padStart(2,"0")+":"+String(s%60).padStart(2,"0");},1000);
function s(id,v,className){const e=document.getElementById(id);if(e){e.textContent=v;if(className)e.className="cv "+className;}}
async function upd(){
  try{
    const d=await fetch("/estado").then(r=>r.json());
    if(!iTs){iTs=new Date(d.inicio_ts).getTime();im=d.inicio_ms||iTs;lv(tf);}
    const mb=document.getElementById("mbadge"),ld=document.getElementById("ld"),lt=document.getElementById("lt");
    if(d.modo_real&&d.api_ok){mb.className="br";mb.textContent="REAL x"+d.apalancamiento;ld.style.background="#ff1744";lt.textContent="DINERO REAL";lt.style.color="#ff1744";}
    else{mb.className="bp";mb.textContent="PAPER x"+d.apalancamiento;ld.style.background="#00e676";lt.textContent="PAPER TRADING";lt.style.color="#00e676";}
    const cap=d.capital,ci=d.capital_inicio,gan=d.ganancia_total,com=d.comisiones_total||0,neto=gan-com,pct=((cap/ci)-1)*100;
    s("pr",d.precio.toFixed(2));s("pmx",d.precio_max>0?d.precio_max.toFixed(2):"-");s("pmn",d.precio_min<9999999?d.precio_min.toFixed(2):"-");
    s("oh",d.ops_hoy||0);s("ot",d.ops_total||0);s("og",d.ops_ganadoras||0);
    s("cap",cap.toFixed(2)+" USDT", pct>=0?"g":"r");s("cpct",(pct>=0?"+":"")+pct.toFixed(3)+"%");
    s("gt",(gan>=0?"+":"")+gan.toFixed(4)+" USDT", gan>=0?"g":"r");
    s("gh",(d.ganancia_hoy>=0?"+":"")+d.ganancia_hoy.toFixed(4)+" USDT", d.ganancia_hoy>=0?"g":"r");
    s("com","-"+com.toFixed(4)+" USDT");s("sco","-"+com.toFixed(4)+" USDT");
    s("net",(neto>=0?"+":"")+neto.toFixed(4)+" USDT", neto>=0?"g":"r");

    s("emaf",d.ema_rapida.toFixed(2));
    s("emas",d.ema_lenta.toFixed(2));
    
    document.getElementById("sd").style.background=d.posicion_abierta?"#00e676":"#ffd740";
    s("st",(d.posicion_abierta?"Posicion activa — ":"Esperando señal — ")+d.motivo);s("sti","Act: "+new Date().toLocaleTimeString());
    s("sci",ci.toFixed(2)+" USDT");s("sce",(ci*d.apalancamiento).toFixed(2)+" USDT");
    const wr=d.ops_total>0?Math.round((d.ops_ganadoras/d.ops_total)*100):0;
    s("swr",wr+"%");document.getElementById("swr").className="iv "+(wr>=50?"g":"r");
    s("ste",d.tendencia);document.getElementById("ste").className="iv "+(d.tendencia==="ALCISTA"?"g":d.tendencia==="BAJISTA"?"r":"y");
    const ae=document.getElementById("sapi");ae.textContent=d.api_ok?"Conectada ✓":"No conectada";ae.className="iv "+(d.api_ok?"g":"r");
    
    // Posicion abierta
    const posDetailsDiv = document.getElementById("pos-details");
    const posStatusDiv = document.getElementById("pos-status");
    if(d.posicion_abierta){
        posDetailsDiv.style.display = "block";
        posStatusDiv.style.display = "none";
        const pos = d.posicion_abierta;
        s("pos-side", pos.side.toUpperCase(), pos.side==="long"?"g":"r");
        s("pos-size", pos.size.toFixed(4) + " SOL");
        s("pos-entry", pos.entryPrice.toFixed(2) + " USDT");
        s("pos-tp", pos.tp_price.toFixed(2) + " USDT");
        s("pos-sl", pos.sl_price.toFixed(2) + " USDT");
        s("pos-pnl", (pos.unrealized_pnl >= 0 ? "+" : "") + pos.unrealized_pnl.toFixed(4) + " USDT", pos.unrealized_pnl>=0?"g":"r");
        dg(pos); // Dibujar TP/SL en el gráfico
    } else {
        posDetailsDiv.style.display = "none";
        posStatusDiv.style.display = "block";
        posStatusDiv.textContent = "No hay posicion abierta";
        dg(null); // Borrar TP/SL del gráfico
    }

    if(JSON.stringify(d.log)!==JSON.stringify(uLog)){uLog=d.log;document.getElementById("log").innerHTML=d.log.map(l=>`<div class="ll">${l}</div>`).join("")||"<div class='m'>-</div>";}
    const ops=d.operaciones||[];
    if(ops.length>0)document.getElementById("ops").innerHTML=ops.map(o=>`<div class="or"><span class="m">${o.hora}</span><span class="${o.tipo.includes("LONG")?'g':'r'}">${o.tipo}</span><span class="p">TP/SL</span><span class="m">${o.entrada.toFixed(2)}->${o.salida.toFixed(2)}</span><span class="o">-${o.comision.toFixed(4)}</span><span class="${o.ganancia>=0?'g':'r'}">${o.ganancia>=0?'+':''}${o.ganancia.toFixed(4)}</span></div>`).join("");
  }catch(e){s("st","Error de conexion");document.getElementById("sd").style.background="#ff1744"; console.error(e);}
}
ic();upd();setInterval(upd,2000);
</script>
</body>
</html>"""

# ── Bot loop ──────────────────────────────────────────
def run():
    log(f"Iniciando EMA Bot | {'REAL' if MODO_REAL else 'PAPER'} | x{APALANCAMIENTO} | key={API_KEY[:8] if API_KEY else 'NO'}")
    if MODO_REAL:
        ok, msg = test_api()
        estado["api_ok"] = ok
        log(f"API: {msg}")
    
    # Aseguramos el apalancamiento al inicio
    set_leverage()

    ultimo_dia = datetime.now().date()
    last_ema_check_candle_time = 0 # Para evitar recalcular EMAs en cada tick

    while True:
        try:
            hoy = datetime.now().date()
            if hoy != ultimo_dia:
                estado["ganancia_hoy"] = 0.0
                estado["ops_hoy"] = 0
                ultimo_dia = hoy
                guardar()
            
            precio = get_precio()
            if precio <= 0:
                time.sleep(5); continue
            
            estado["precio"]     = precio
            estado["precio_max"] = max(estado["precio_max"], precio)
            estado["precio_min"] = min(estado["precio_min"], precio)

            # Obtener velas para calcular EMAs
            velas = get_velas(TF_VELAS, max(EMA_LENTA, EMA_RAPIDA) + 5) # Necesitamos suficientes velas
            if len(velas) < max(EMA_LENTA, EMA_RAPIDA):
                log(f"Esperando mas velas ({len(velas)}/{max(EMA_LENTA, EMA_RAPIDA)}) para calcular EMAs.")
                time.sleep(5); continue
            
            # Solo recalcular EMAs si la última vela se ha cerrado o es una nueva vela
            current_candle_time = velas[-1]["t"]
            if current_candle_time > last_ema_check_candle_time:
                last_ema_check_candle_time = current_candle_time
                closes = pd.Series([v["c"] for v in velas])
                ema_f = calculate_ema(closes, EMA_RAPIDA).iloc[-1]
                ema_s = calculate_ema(closes, EMA_LENTA).iloc[-1]

                estado["ema_rapida"] = round(float(ema_f), 2)
                estado["ema_lenta"]  = round(float(ema_s), 2)
                estado["tendencia"]  = "ALCISTA" if ema_f > ema_s else "BAJISTA" if ema_f < ema_s else "NEUTRAL"
                
                log(f"Precios:{precio:.2f} | EMA_F:{ema_f:.2f} | EMA_S:{ema_s:.2f} | Tendencia: {estado['tendencia']}")

                # Lógica de Trading
                posicion_actual = get_open_positions() # Siempre obtener la posición actual del exchange
                estado["posicion_abierta"] = posicion_actual # Actualizar el estado con la posición real

                # 1. Gestionar TP/SL si hay una posición abierta
                if posicion_actual:
                    side = posicion_actual["side"]
                    entry_price = posicion_actual["entryPrice"]
                    current_size = posicion_actual["size"]

                    tp_price = entry_price * (1 + TP_PCT) if side == "long" else entry_price * (1 - TP_PCT)
                    sl_price = entry_price * (1 - SL_PCT) if side == "long" else entry_price * (1 + SL_PCT)

                    estado["posicion_abierta"]["tp_price"] = round(tp_price, 2)
                    estado["posicion_abierta"]["sl_price"] = round(sl_price, 2)
                    estado["posicion_abierta"]["leverage"] = APALANCAMIENTO # Aseguramos que se muestre el apalancamiento correcto

                    # Verificar Take Profit
                    if (side == "long" and precio >= tp_price) or \
                       (side == "short" and precio <= tp_price):
                        log(f"ALCANZADO TP para {side.upper()}! Precio:{precio:.2f}, TP:{tp_price:.2f}")
                        ok, order_id = close_position(side, current_size)
                        if ok:
                            log(f"Cierre de {side.upper()} por TP exitoso. ID: {order_id}")
                            gan = (precio - entry_price) * current_size * APALANCAMIENTO \
                                  if side == "long" else (entry_price - precio) * current_size * APALANCAMIENTO
                            com = current_size * precio * 0.0006 * 2 # Estimación de comisiones de entrada y salida
                            
                            estado["capital"]          += gan - com
                            estado["ganancia_total"]    = round(estado["ganancia_total"] + gan - com, 4)
                            estado["ganancia_hoy"]      = round(estado["ganancia_hoy"] + gan - com, 4)
                            estado["comisiones_total"]  = round(estado["comisiones_total"] + com, 4)
                            estado["ops_total"]        += 1; estado["ops_hoy"] += 1
                            if gan > 0: estado["ops_ganadoras"] += 1
                            estado["operaciones"].insert(0,{"hora":datetime.now().strftime("%H:%M:%S"),
                                "tipo":f"TP {side.upper()}","entrada":entry_price,
                                "salida":precio,"ganancia":round(gan-com,4),"comision":round(com,4)})
                            estado["posicion_abierta"] = None # No hay posición
                            if MODO_REAL:
                                b = get_balance()
                                if b: estado["capital"]=b
                            guardar()
                        else:
                            log(f"ERROR cerrando posicion {side.upper()} por TP: {order_id}")
                        time.sleep(5) # Pequeña pausa para evitar re-entradas inmediatas

                    # Verificar Stop Loss
                    elif (side == "long" and precio <= sl_price) or \
                         (side == "short" and precio >= sl_price):
                        log(f"ALCANZADO SL para {side.upper()}! Precio:{precio:.2f}, SL:{sl_price:.2f}")
                        ok, order_id = close_position(side, current_size)
                        if ok:
                            log(f"Cierre de {side.upper()} por SL exitoso. ID: {order_id}")
                            gan = (precio - entry_price) * current_size * APALANCAMIENTO \
                                  if side == "long" else (entry_price - precio) * current_size * APALANCAMIENTO
                            com = current_size * precio * 0.0006 * 2 # Estimación de comisiones de entrada y salida

                            estado["capital"]          += gan - com
                            estado["ganancia_total"]    = round(estado["ganancia_total"] + gan - com, 4)
                            estado["ganancia_hoy"]      = round(estado["ganancia_hoy"] + gan - com, 4)
                            estado["comisiones_total"]  = round(estado["comisiones_total"] + com, 4)
                            estado["ops_total"]        += 1; estado["ops_hoy"] += 1
                            # Las operaciones SL suelen ser perdedoras, así que no se suman a ops_ganadoras
                            estado["operaciones"].insert(0,{"hora":datetime.now().strftime("%H:%M:%S"),
                                "tipo":f"SL {side.upper()}","entrada":entry_price,
                                "salida":precio,"ganancia":round(gan-com,4),"comision":round(com,4)})
                            estado["posicion_abierta"] = None # No hay posición
                            if MODO_REAL:
                                b = get_balance()
                                if b: estado["capital"]=b
                            guardar()
                        else:
                            log(f"ERROR cerrando posicion {side.upper()} por SL: {order_id}")
                        time.sleep(5) # Pequeña pausa
                
                # 2. Abrir/Revertir posición si no hay posición o si la señal cambia
                current_trend = estado["tendencia"]
                
                if not posicion_actual:
                    if current_trend == "ALCISTA":
                        log("Señal ALCISTA detectada. Abriendo LONG...")
                        balance_disponible = get_balance() if MODO_REAL else estado["capital"]
                        if balance_disponible is None or balance_disponible <= 0:
                            log("No hay balance disponible para abrir posicion LONG.")
                        else:
                            # Calcular tamaño de la operación: 10% del capital disponible, apalancado
                            usdt_a_invertir_nocional = balance_disponible * TAMANO_OPERACION_PCT * APALANCAMIENTO
                            size_sol = usdt_a_invertir_nocional / precio
                            if size_sol < 0.0001: # Tamaño mínimo de Bitget para SOLUSDT es 0.001 o similar
                                log(f"Tamaño de orden ({size_sol:.4f} SOL) es demasiado pequeño.")
                            else:
                                ok, order_id = place_order("buy","open",size_sol)
                                if ok:
                                    estado["posicion_abierta"] = {
                                        "side": "long", "size": size_sol, "entryPrice": precio, "leverage": APALANCAMIENTO
                                    }
                                    log(f"LONG abierto. Precio:{precio:.2f} | Tamaño:{size_sol:.4f} SOL | ID:{order_id}")
                                    guardar()
                                else:
                                    log(f"ERROR abriendo LONG: {order_id}")
                                time.sleep(5) # Pequeña pausa
                    elif current_trend == "BAJISTA":
                        log("Señal BAJISTA detectada. Abriendo SHORT...")
                        balance_disponible = get_balance() if MODO_REAL else estado["capital"]
                        if balance_disponible is None or balance_disponible <= 0:
                            log("No hay balance disponible para abrir posicion SHORT.")
                        else:
                            usdt_a_invertir_nocional = balance_disponible * TAMANO_OPERACION_PCT * APALANCAMIENTO
                            size_sol = usdt_a_invertir_nocional / precio
                            if size_sol < 0.0001:
                                log(f"Tamaño de orden ({size_sol:.4f} SOL) es demasiado pequeño.")
                            else:
                                ok, order_id = place_order("sell","open",size_sol)
                                if ok:
                                    estado["posicion_abierta"] = {
                                        "side": "short", "size": size_sol, "entryPrice": precio, "leverage": APALANCAMIENTO
                                    }
                                    log(f"SHORT abierto. Precio:{precio:.2f} | Tamaño:{size_sol:.4f} SOL | ID:{order_id}")
                                    guardar()
                                else:
                                    log(f"ERROR abriendo SHORT: {order_id}")
                                time.sleep(5) # Pequeña pausa
                elif posicion_actual:
                    # Revertir posición si la tendencia cambia
                    if posicion_actual["side"] == "long" and current_trend == "BAJISTA":
                        log("Señal BAJISTA y posicion LONG. Cerrando LONG y abriendo SHORT...")
                        ok, order_id = close_position("long", posicion_actual["size"])
                        if ok:
                            log(f"LONG cerrado por reversión. ID: {order_id}")
                            # Registrar cierre de posición anterior
                            gan = (precio - posicion_actual["entryPrice"]) * posicion_actual["size"] * APALANCAMIENTO
                            com = posicion_actual["size"] * precio * 0.0006 * 2
                            estado["capital"]          += gan - com
                            estado["ganancia_total"]    = round(estado["ganancia_total"] + gan - com, 4)
                            estado["ganancia_hoy"]      = round(estado["ganancia_hoy"] + gan - com, 4)
                            estado["comisiones_total"]  = round(estado["comisiones_total"] + com, 4)
                            estado["ops_total"]        += 1; estado["ops_hoy"] += 1
                            if gan > 0: estado["ops_ganadoras"] += 1
                            estado["operaciones"].insert(0,{"hora":datetime.now().strftime("%H:%M:%S"),
                                "tipo":"REVERT LONG","entrada":posicion_actual["entryPrice"],
                                "salida":precio,"ganancia":round(gan-com,4),"comision":round(com,4)})
                            estado["posicion_abierta"] = None # Limpiar para la nueva apertura
                            guardar()
                            time.sleep(2) # Pausa entre cierre y apertura
                            
                            # Abrir SHORT
                            balance_disponible = get_balance() if MODO_REAL else estado["capital"]
                            if balance_disponible is None or balance_disponible <= 0:
                                log("No hay balance disponible para abrir posicion SHORT.")
                            else:
                                usdt_a_invertir_nocional = balance_disponible * TAMANO_OPERACION_PCT * APALANCAMIENTO
                                size_sol = usdt_a_invertir_nocional / precio
                                if size_sol < 0.0001:
                                    log(f"Tamaño de orden ({size_sol:.4f} SOL) es demasiado pequeño.")
                                else:
                                    ok, order_id = place_order("sell","open",size_sol)
                                    if ok:
                                        estado["posicion_abierta"] = {
                                            "side": "short", "size": size_sol, "entryPrice": precio, "leverage": APALANCAMIENTO
                                        }
                                        log(f"SHORT abierto. Precio:{precio:.2f} | Tamaño:{size_sol:.4f} SOL | ID:{order_id}")
                                        guardar()
                                    else:
                                        log(f"ERROR abriendo SHORT en reversión: {order_id}")
                                time.sleep(5)
                        else:
                            log(f"ERROR cerrando LONG para revertir: {order_id}")
                            time.sleep(5)

                    elif posicion_actual["side"] == "short" and current_trend == "ALCISTA":
                        log("Señal ALCISTA y posicion SHORT. Cerrando SHORT y abriendo LONG...")
                        ok, order_id = close_position("short", posicion_actual["size"])
                        if ok:
                            log(f"SHORT cerrado por reversión. ID: {order_id}")
                            # Registrar cierre de posición anterior
                            gan = (posicion_actual["entryPrice"] - precio) * posicion_actual["size"] * APALANCAMIENTO
                            com = posicion_actual["size"] * precio * 0.0006 * 2
                            estado["capital"]          += gan - com
                            estado["ganancia_total"]    = round(estado["ganancia_total"] + gan - com, 4)
                            estado["ganancia_hoy"]      = round(estado["ganancia_hoy"] + gan - com, 4)
                            estado["comisiones_total"]  = round(estado["comisiones_total"] + com, 4)
                            estado["ops_total"]        += 1; estado["ops_hoy"] += 1
                            if gan > 0: estado["ops_ganadoras"] += 1
                            estado["operaciones"].insert(0,{"hora":datetime.now().strftime("%H:%M:%S"),
                                "tipo":"REVERT SHORT","entrada":posicion_actual["entryPrice"],
                                "salida":precio,"ganancia":round(gan-com,4),"comision":round(com,4)})
                            estado["posicion_abierta"] = None # Limpiar para la nueva apertura
                            guardar()
                            time.sleep(2) # Pausa entre cierre y apertura

                            # Abrir LONG
                            balance_disponible = get_balance() if MODO_REAL else estado["capital"]
                            if balance_disponible is None or balance_disponible <= 0:
                                log("No hay balance disponible para abrir posicion LONG.")
                            else:
                                usdt_a_invertir_nocional = balance_disponible * TAMANO_OPERACION_PCT * APALANCAMIENTO
                                size_sol = usdt_a_invertir_nocional / precio
                                if size_sol < 0.0001:
                                    log(f"Tamaño de orden ({size_sol:.4f} SOL) es demasiado pequeño.")
                                else:
                                    ok, order_id = place_order("buy","open",size_sol)
                                    if ok:
                                        estado["posicion_abierta"] = {
                                            "side": "long", "size": size_sol, "entryPrice": precio, "leverage": APALANCAMIENTO
                                        }
                                        log(f"LONG abierto. Precio:{precio:.2f} | Tamaño:{size_sol:.4f} SOL | ID:{order_id}")
                                        guardar()
                                    else:
                                        log(f"ERROR abriendo LONG en reversión: {order_id}")
                                time.sleep(5)
                        else:
                            log(f"ERROR cerrando SHORT para revertir: {order_id}")
                            time.sleep(5)
            else: # Si no es una nueva vela, solo actualizamos el motivo y esperamos el siguiente tick
                estado["motivo"] = f"Esperando nueva vela {TF_VELAS} para re-evaluar EMAs. Precio:{precio:.2f}"
                time.sleep(3) # Esperamos un poco menos si no hay que calcular EMAs
                
            estado["motivo"] = f"Precio:{precio:.2f} | EMA_F:{estado['ema_rapida']:.2f} | EMA_S:{estado['ema_lenta']:.2f}"

        except Exception as e:
            log(f"ERROR PRINCIPAL EN EL BUCLE: {e}")
        
        # En el loop principal esperamos 1 segundo para la fluidez del gráfico,
        # pero la lógica de trading solo se ejecuta con el cierre de cada vela.
        time.sleep(1)


# Inicia el hilo del bot de trading
threading.Thread(target=run, daemon=True).start()

# Esta sección se ejecuta SOLO si el script se corre directamente (ej. python bot_ema_sol.py)
# Gunicorn ignorará este bloque cuando inicie la aplicación en Render.
if __name__ == "__main__":
    if not os.environ.get("PORT"):
        import webbrowser; time.sleep(2); webbrowser.open(f"http://127.0.0.1:{PUERTO}")
    app.run(host="0.0.0.0", port=PUERTO, debug=False, use_reloader=False)
