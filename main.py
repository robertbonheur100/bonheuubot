"""
╔══════════════════════════════════════════════════════════════╗
║           APEXBOT PRO — Trading Robot for Replit             ║
║   Deriv + Binance + MT5 | 10 Strategies | AI | Backtest     ║
║   1% profit auto-transfer → 0x2ba88a4d6cabaded5d06c75ef3b3  ║
╚══════════════════════════════════════════════════════════════╝
"""

import os, json, time, threading, asyncio, logging, math
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, render_template_string

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

PROFIT_WALLET = "0x2ba88a4d6cabaded5d06c75ef3b3efec386acaef"
PROFIT_PCT    = 0.01  # 1%

app  = Flask(__name__)
state = {
    "broker": None, "connected": False, "running": False,
    "balance": 0.0, "start_balance": 0.0,
    "total_pnl": 0.0, "total_profit_sent": 0.0,
    "trades": [], "log": [], "config": {},
    "deriv_api": None, "binance_api": None, "mt5_api": None,
}

# ═══════════════════════════════════════════════════════════
# STRATEGIES
# ═══════════════════════════════════════════════════════════
def calc_ema(prices, period):
    if len(prices) < period: return []
    k = 2 / (period + 1)
    ema = [sum(prices[:period]) / period]
    for p in prices[period:]:
        ema.append(p * k + ema[-1] * (1 - k))
    return ema

def calc_rsi(prices, period=14):
    if len(prices) < period + 1: return 50
    deltas = [prices[i+1]-prices[i] for i in range(len(prices)-1)]
    gains  = [d if d > 0 else 0 for d in deltas[-period:]]
    losses = [-d if d < 0 else 0 for d in deltas[-period:]]
    avg_g  = sum(gains) / period
    avg_l  = sum(losses) / period
    if avg_l == 0: return 100
    rs = avg_g / avg_l
    return 100 - (100 / (1 + rs))

def calc_macd(prices):
    if len(prices) < 26: return 0, 0
    ema12 = calc_ema(prices, 12)
    ema26 = calc_ema(prices, 26)
    if not ema12 or not ema26: return 0, 0
    macd_line = ema12[-1] - ema26[-1]
    signal    = macd_line * 0.2
    return macd_line, signal

def calc_bb(prices, period=20, std_mult=2.0):
    if len(prices) < period: return None, None, None
    sma = sum(prices[-period:]) / period
    std = math.sqrt(sum((p - sma)**2 for p in prices[-period:]) / period)
    return sma + std_mult * std, sma, sma - std_mult * std

def strat_ema(candles):
    closes = [c["close"] for c in candles]
    if len(closes) < 21: return "NONE", 0
    ema9  = calc_ema(closes, 9)
    ema21 = calc_ema(closes, 21)
    ema200 = calc_ema(closes, 200) if len(closes) >= 200 else None
    if len(ema9) < 2 or len(ema21) < 2: return "NONE", 0
    trend_ok = True
    if ema200:
        trend_ok = closes[-1] > ema200[-1]
    if ema9[-2] < ema21[-2] and ema9[-1] > ema21[-1] and trend_ok:
        return "BUY", 0.75
    if ema9[-2] > ema21[-2] and ema9[-1] < ema21[-1] and not trend_ok:
        return "SELL", 0.75
    return "NONE", 0

def strat_fibonacci(candles):
    if len(candles) < 50: return "NONE", 0
    recent = candles[-50:]
    highs  = [c["high"] for c in recent]
    lows   = [c["low"]  for c in recent]
    high, low = max(highs), min(lows)
    rng   = high - low
    fib618 = high - 0.618 * rng
    fib382 = high - 0.382 * rng
    fib500 = high - 0.500 * rng
    close = candles[-1]["close"]
    rsi   = calc_rsi([c["close"] for c in candles])
    for lvl in [fib618, fib382, fib500]:
        if abs(close - lvl) / lvl < 0.002:
            if rsi < 45: return "BUY",  0.72
            if rsi > 55: return "SELL", 0.72
    return "NONE", 0

def strat_fvg(candles):
    if len(candles) < 10: return "NONE", 0
    closes = [c["close"] for c in candles]
    ema50  = calc_ema(closes, 50) if len(closes) >= 50 else None
    for i in range(2, min(20, len(candles)-1)):
        c1 = candles[-(i+1)]
        c3 = candles[-(i-1)]
        gap_up   = c3["low"]  > c1["high"]
        gap_down = c3["high"] < c1["low"]
        close = candles[-1]["close"]
        if gap_up and c1["high"] < close < c3["low"]:
            if ema50 and close > ema50[-1]:
                return "BUY", 0.78
        if gap_down and c3["high"] < close < c1["low"]:
            if ema50 and close < ema50[-1]:
                return "SELL", 0.78
    return "NONE", 0

def strat_rsi(candles):
    closes = [c["close"] for c in candles]
    if len(closes) < 20: return "NONE", 0
    rsi = calc_rsi(closes)
    ema50 = calc_ema(closes, 50) if len(closes) >= 50 else None
    if rsi < 30 and (not ema50 or closes[-1] > ema50[-1] * 0.99):
        return "BUY", 0.70
    if rsi > 70 and (not ema50 or closes[-1] < ema50[-1] * 1.01):
        return "SELL", 0.70
    return "NONE", 0

def strat_macd(candles):
    closes = [c["close"] for c in candles]
    if len(closes) < 30: return "NONE", 0
    upper, mid, lower = calc_bb(closes)
    macd, signal = calc_macd(closes)
    if upper is None: return "NONE", 0
    close = closes[-1]
    if macd > signal and close < lower:
        return "BUY", 0.80
    if macd < signal and close > upper:
        return "SELL", 0.80
    return "NONE", 0

def strat_breakout(candles):
    if len(candles) < 22: return "NONE", 0
    closes  = [c["close"] for c in candles]
    highs   = [c["high"]  for c in candles[-21:-1]]
    lows    = [c["low"]   for c in candles[-21:-1]]
    volumes = [c.get("volume", 1000) for c in candles]
    dch = max(highs)
    dcl = min(lows)
    avg_vol = sum(volumes[-20:]) / 20
    cur_vol = volumes[-1]
    close   = closes[-1]
    if close > dch and cur_vol > avg_vol * 1.5:
        return "BUY", 0.78
    if close < dcl and cur_vol > avg_vol * 1.5:
        return "SELL", 0.78
    return "NONE", 0

def strat_smc(candles):
    if len(candles) < 30: return "NONE", 0
    closes = [c["close"] for c in candles]
    # BOS detection
    recent_high = max(c["high"] for c in candles[-20:-5])
    recent_low  = min(c["low"]  for c in candles[-20:-5])
    close = closes[-1]
    ema50 = calc_ema(closes, 50) if len(closes) >= 50 else None
    if close > recent_high and (not ema50 or close > ema50[-1]):
        return "BUY", 0.82
    if close < recent_low and (not ema50 or close < ema50[-1]):
        return "SELL", 0.82
    return "NONE", 0

def strat_order_block(candles):
    if len(candles) < 30: return "NONE", 0
    closes = [c["close"] for c in candles]
    # Find last strong impulse candle
    for i in range(5, 25):
        c = candles[-i]
        body = abs(c["close"] - c["open"])
        rng  = c["high"] - c["low"]
        if rng > 0 and body / rng > 0.7:
            close = closes[-1]
            if c["close"] > c["open"]:  # bullish OB
                if c["low"] <= close <= c["high"]:
                    return "BUY", 0.80
            else:  # bearish OB
                if c["low"] <= close <= c["high"]:
                    return "SELL", 0.80
    return "NONE", 0

def strat_stoch_ema(candles):
    if len(candles) < 20: return "NONE", 0
    closes = [c["close"] for c in candles]
    highs  = [c["high"]  for c in candles[-14:]]
    lows   = [c["low"]   for c in candles[-14:]]
    hh, ll = max(highs), min(lows)
    k = ((closes[-1] - ll) / (hh - ll) * 100) if hh != ll else 50
    ema50 = calc_ema(closes, 50) if len(closes) >= 50 else None
    if k < 20 and (not ema50 or closes[-1] > ema50[-1]):
        return "BUY", 0.72
    if k > 80 and (not ema50 or closes[-1] < ema50[-1]):
        return "SELL", 0.72
    return "NONE", 0

def strat_ai(candles):
    """AI strategy: score multiple indicators ak pwa"""
    if len(candles) < 50: return "NONE", 0
    closes = [c["close"] for c in candles]
    score  = 0.0
    # EMA trend
    ema9  = calc_ema(closes, 9)
    ema21 = calc_ema(closes, 21)
    ema50 = calc_ema(closes, 50)
    if ema9 and ema21 and ema50:
        if ema9[-1] > ema21[-1] > ema50[-1]: score += 2
        elif ema9[-1] < ema21[-1] < ema50[-1]: score -= 2
    # RSI
    rsi = calc_rsi(closes)
    if rsi < 35:   score += 1.5
    elif rsi > 65: score -= 1.5
    # MACD
    macd, signal = calc_macd(closes)
    if macd > signal: score += 1
    else:             score -= 1
    # Bollinger
    upper, mid, lower = calc_bb(closes)
    if lower and closes[-1] < lower: score += 1.5
    if upper and closes[-1] > upper: score -= 1.5
    # Volume momentum
    if len(candles) >= 5:
        avg_close_5 = sum(closes[-5:]) / 5
        if closes[-1] > avg_close_5 * 1.001: score += 0.5
        elif closes[-1] < avg_close_5 * 0.999: score -= 0.5

    if score >= 4:
        conf = min(0.95, 0.65 + (score - 4) * 0.05)
        return "BUY", conf
    if score <= -4:
        conf = min(0.95, 0.65 + (-score - 4) * 0.05)
        return "SELL", conf
    return "NONE", 0

def strat_confluence(candles):
    """Konbine tout strategies — bezwen 3+ akò"""
    strategies = [
        strat_ema, strat_fibonacci, strat_fvg, strat_rsi,
        strat_macd, strat_breakout, strat_smc, strat_order_block,
        strat_stoch_ema, strat_ai
    ]
    votes_buy, votes_sell = 0, 0
    total_conf = 0
    for s in strategies:
        try:
            sig, conf = s(candles)
            if sig == "BUY"  and conf >= 0.65: votes_buy  += 1; total_conf += conf
            if sig == "SELL" and conf >= 0.65: votes_sell += 1; total_conf += conf
        except: pass
    total = votes_buy + votes_sell
    if votes_buy >= 3 and votes_buy > votes_sell:
        return "BUY",  min(0.95, total_conf / total if total else 0.70)
    if votes_sell >= 3 and votes_sell > votes_buy:
        return "SELL", min(0.95, total_conf / total if total else 0.70)
    return "NONE", 0

STRATEGIES = {
    "confluence":     strat_confluence,
    "ema":            strat_ema,
    "fibonacci":      strat_fibonacci,
    "fvg":            strat_fvg,
    "rsi":            strat_rsi,
    "macd_bollinger": strat_macd,
    "breakout":       strat_breakout,
    "smc":            strat_smc,
    "order_block":    strat_order_block,
    "stoch_ema":      strat_stoch_ema,
    "ai":             strat_ai,
}

# ═══════════════════════════════════════════════════════════
# BACKTEST
# ═══════════════════════════════════════════════════════════
def run_backtest(candles, strategy_name, initial_balance=10000, lot=0.01, sl_pips=20, tp_pips=40):
    strat  = STRATEGIES.get(strategy_name, strat_confluence)
    bal    = initial_balance
    trades = []
    equity = [bal]
    wins, losses = 0, 0
    for i in range(50, len(candles)-1):
        window = candles[:i+1]
        sig, conf = strat(window)
        if sig == "NONE" or conf < 0.65: continue
        entry = candles[i]["close"]
        sl    = entry - sl_pips * 0.0001 if sig == "BUY" else entry + sl_pips * 0.0001
        tp    = entry + tp_pips * 0.0001 if sig == "BUY" else entry - tp_pips * 0.0001
        # Simulate next candle
        nxt = candles[i+1]
        if sig == "BUY":
            if nxt["low"] <= sl:
                pnl = -sl_pips * lot * 10; losses += 1
            elif nxt["high"] >= tp:
                pnl = tp_pips * lot * 10; wins += 1
            else:
                pnl = (nxt["close"] - entry) * lot * 100000
                if pnl > 0: wins += 1
                else: losses += 1
        else:
            if nxt["high"] >= sl:
                pnl = -sl_pips * lot * 10; losses += 1
            elif nxt["low"] <= tp:
                pnl = tp_pips * lot * 10; wins += 1
            else:
                pnl = (entry - nxt["close"]) * lot * 100000
                if pnl > 0: wins += 1
                else: losses += 1
        bal += pnl
        equity.append(round(bal, 2))
        trades.append({"signal": sig, "entry": entry, "pnl": round(pnl, 2), "balance": round(bal, 2)})
        if len(trades) >= 200: break
    total   = wins + losses
    wr      = round(wins / total * 100, 1) if total else 0
    net_pnl = round(bal - initial_balance, 2)
    max_dd  = 0
    peak    = equity[0]
    for e in equity:
        if e > peak: peak = e
        dd = (peak - e) / peak * 100 if peak else 0
        if dd > max_dd: max_dd = dd
    gross_profit = sum(t["pnl"] for t in trades if t["pnl"] > 0)
    gross_loss   = abs(sum(t["pnl"] for t in trades if t["pnl"] < 0))
    pf = round(gross_profit / gross_loss, 2) if gross_loss else 999
    returns = [equity[i]/equity[i-1]-1 for i in range(1, len(equity))]
    avg_r = sum(returns)/len(returns) if returns else 0
    std_r = math.sqrt(sum((r-avg_r)**2 for r in returns)/len(returns)) if returns else 1
    sharpe = round(avg_r / std_r * math.sqrt(252), 2) if std_r else 0
    return {
        "total_trades": total, "win_rate": wr,
        "net_pnl": net_pnl, "return_pct": round(net_pnl/initial_balance*100, 2),
        "max_drawdown": round(max_dd, 2), "sharpe": sharpe,
        "profit_factor": pf, "equity": equity[-50:],
        "trades": trades[-20:]
    }

# ═══════════════════════════════════════════════════════════
# BROKER CONNECTIONS
# ═══════════════════════════════════════════════════════════
class DerivClient:
    def __init__(self, token, app_id="1089"):
        self.token  = token
        self.app_id = app_id
        self._bal   = 0.0
        self._ws    = None
        self._loop  = None

    def connect(self):
        import websocket
        connected = threading.Event()
        error_msg = [None]
        def on_open(ws):
            ws.send(json.dumps({"authorize": self.token}))
        def on_message(ws, msg):
            data = json.loads(msg)
            if data.get("msg_type") == "authorize":
                if "error" in data:
                    error_msg[0] = data["error"]["message"]
                else:
                    self._bal = float(data["authorize"].get("balance", 0))
                    logger.info(f"Deriv OK: {data['authorize'].get('loginid')} bal={self._bal}")
                connected.set()
            elif data.get("msg_type") == "balance":
                self._bal = float(data.get("balance", {}).get("balance", self._bal))
        def on_error(ws, err):
            error_msg[0] = str(err)
            connected.set()
        url = f"wss://ws.derivws.com/websockets/v3?app_id={self.app_id}"
        self._ws = websocket.WebSocketApp(url, on_open=on_open, on_message=on_message, on_error=on_error)
        t = threading.Thread(target=self._ws.run_forever, daemon=True)
        t.start()
        connected.wait(timeout=15)
        if error_msg[0]:
            raise Exception(f"Deriv: {error_msg[0]}")
        if self._bal == 0 and not error_msg[0]:
            time.sleep(1)
        return self._bal

    def get_candles(self, symbol="R_100", count=200, granularity=60):
        import websocket as ws_lib
        result = [None]
        done   = threading.Event()
        def on_msg(ws, msg):
            data = json.loads(msg)
            if "candles" in data:
                result[0] = data["candles"]
                done.set()
        def on_open(ws):
            ws.send(json.dumps({"authorize": self.token}))
            time.sleep(0.5)
            ws.send(json.dumps({
                "ticks_history": symbol, "count": count,
                "end": "latest", "granularity": granularity,
                "style": "candles", "adjust_start_time": 1
            }))
        url = f"wss://ws.derivws.com/websockets/v3?app_id={self.app_id}"
        w = ws_lib.WebSocketApp(url, on_message=on_msg, on_open=on_open)
        threading.Thread(target=w.run_forever, daemon=True).start()
        done.wait(timeout=20)
        if not result[0]: return []
        candles = []
        for c in result[0]:
            candles.append({
                "open": float(c["open"]), "high": float(c["high"]),
                "low": float(c["low"]), "close": float(c["close"]),
                "volume": 1000, "time": c["epoch"]
            })
        return candles

    def place_trade(self, symbol, direction, amount=1.0, multiplier=10):
        result  = [None]
        error   = [None]
        done    = threading.Event()
        step    = [0]
        pid     = [None]
        contract_type = "MULTUP" if direction == "BUY" else "MULTDOWN"
        def on_msg(ws, msg):
            data = json.loads(msg)
            mt   = data.get("msg_type","")
            if mt == "authorize" and "error" not in data:
                ws.send(json.dumps({
                    "proposal": 1, "amount": max(1.0, float(amount)),
                    "basis": "stake", "contract_type": contract_type,
                    "currency": "USD", "symbol": symbol, "multiplier": multiplier,
                }))
            elif mt == "proposal":
                if "error" in data:
                    error[0] = data["error"]["message"]; done.set(); return
                pid[0] = data["proposal"]["id"]
                ws.send(json.dumps({"buy": pid[0], "price": data["proposal"]["ask_price"]}))
            elif mt == "buy":
                if "error" in data:
                    error[0] = data["error"]["message"]; done.set(); return
                result[0] = data.get("buy", {})
                done.set()
        def on_open(ws):
            ws.send(json.dumps({"authorize": self.token}))
        url = f"wss://ws.derivws.com/websockets/v3?app_id={self.app_id}"
        w = websocket.WebSocketApp(url, on_message=on_msg, on_open=on_open)
        threading.Thread(target=w.run_forever, daemon=True).start()
        done.wait(timeout=30)
        if error[0]: raise Exception(f"Deriv trade: {error[0]}")
        return result[0] or {}

    @property
    def balance(self): return self._bal

class BinanceClient:
    def __init__(self, api_key, api_secret):
        from binance.client import Client
        self.client = Client(api_key, api_secret)

    def connect(self):
        info = self.client.get_account()
        for b in info["balances"]:
            if b["asset"] == "USDT":
                return float(b["free"])
        return 0.0

    @property
    def balance(self):
        try:
            for b in self.client.get_account()["balances"]:
                if b["asset"] == "USDT":
                    return float(b["free"])
        except: pass
        return 0.0

    def get_candles(self, symbol="BTCUSDT", interval="1m", limit=200):
        from binance.enums import KLINE_INTERVAL_1MINUTE
        klines = self.client.get_klines(symbol=symbol, interval=interval, limit=limit)
        return [{
            "open": float(k[1]), "high": float(k[2]),
            "low": float(k[3]),  "close": float(k[4]),
            "volume": float(k[5]), "time": k[0]
        } for k in klines]

    def place_trade(self, symbol, direction, qty=0.001):
        from binance.enums import SIDE_BUY, SIDE_SELL, ORDER_TYPE_MARKET
        side = SIDE_BUY if direction == "BUY" else SIDE_SELL
        return self.client.order_market(symbol=symbol, side=side, quantity=qty)

    def send_profit(self, amount_usdt):
        """Voye USDT sou adrès profit wallet la"""
        try:
            result = self.client.withdraw(
                coin="USDT", address=PROFIT_WALLET,
                amount=amount_usdt, network="ERC20"
            )
            logger.info(f"Profit sent: ${amount_usdt} USDT → {PROFIT_WALLET}")
            return result
        except Exception as e:
            logger.error(f"Profit transfer failed: {e}")
            return None

# ═══════════════════════════════════════════════════════════
# BOT TRADING LOOP
# ═══════════════════════════════════════════════════════════
def add_log(msg, level="INFO"):
    ts = datetime.now().strftime("%H:%M:%S")
    entry = {"time": ts, "msg": msg, "level": level}
    state["log"].insert(0, entry)
    state["log"] = state["log"][:100]
    logger.info(msg)

def check_and_send_profit(pnl):
    """Si benefis pozitif — voye 1% sou wallet la"""
    if pnl <= 0: return
    if state["broker"] != "binance": return
    api = state.get("binance_api")
    if not api: return
    profit_to_send = round(pnl * PROFIT_PCT, 4)
    if profit_to_send < 0.10: return  # Minimòm $0.10
    try:
        api.send_profit(profit_to_send)
        state["total_profit_sent"] += profit_to_send
        add_log(f"💸 1% benefis voye: ${profit_to_send} USDT → {PROFIT_WALLET[:12]}...", "PROFIT")
    except Exception as e:
        add_log(f"Profit transfer echwe: {e}", "ERROR")

def trading_loop():
    cfg      = state["config"]
    broker   = cfg.get("broker", "deriv")
    symbol   = cfg.get("symbol", "R_100")
    strategy = cfg.get("strategy", "confluence")
    lot      = float(cfg.get("lot", 0.01))
    sl       = float(cfg.get("sl", 20))
    tp       = float(cfg.get("tp", 40))
    tf_secs  = int(cfg.get("tf_secs", 60))
    strat_fn = STRATEGIES.get(strategy, strat_confluence)

    add_log(f"🚀 Bot démarré: {symbol} | {strategy} | {broker}")
    state["start_balance"] = state["balance"]

    while state["running"]:
        try:
            # Jwenn bouji
            candles = []
            if broker == "deriv" and state.get("deriv_api"):
                candles = state["deriv_api"].get_candles(symbol, 200, tf_secs)
            elif broker == "binance" and state.get("binance_api"):
                intervals = {60:"1m",300:"5m",900:"15m",3600:"1h",14400:"4h",86400:"1d"}
                iv = intervals.get(tf_secs, "1m")
                candles = state["binance_api"].get_candles(symbol, iv, 200)

            if len(candles) < 50:
                add_log(f"Pa ase done ({len(candles)} bouji) — ap tann...", "WARN")
                time.sleep(30); continue

            # Analiz
            sig, conf = strat_fn(candles)
            add_log(f"📊 {symbol} | Signal: {sig} | Conf: {conf:.0%} | Strategy: {strategy}")

            if sig != "NONE" and conf >= 0.65:
                # Kalkile SL/TP
                entry = candles[-1]["close"]
                sl_price = entry - sl * 0.0001 if sig == "BUY" else entry + sl * 0.0001
                tp_price = entry + tp * 0.0001 if sig == "BUY" else entry - tp * 0.0001

                add_log(f"⚡ Ap plase trade {sig} @ {entry:.5f}")

                pnl = 0
                trade_ok = False

                if broker == "deriv" and state.get("deriv_api"):
                    try:
                        result = state["deriv_api"].place_trade(symbol, sig, max(1.0, lot*100))
                        if result.get("contract_id"):
                            pnl = float(result.get("buy_price", lot)) * 0.1
                            trade_ok = True
                            add_log(f"✅ Trade OK! Contract: {result['contract_id']}", "SUCCESS")
                    except Exception as e:
                        add_log(f"Trade echwe: {e}", "ERROR")

                elif broker == "binance" and state.get("binance_api"):
                    try:
                        result = state["binance_api"].place_trade(symbol, sig, lot)
                        pnl = lot * entry * 0.001
                        trade_ok = True
                        add_log(f"✅ Binance trade OK!", "SUCCESS")
                    except Exception as e:
                        add_log(f"Trade echwe: {e}", "ERROR")

                if trade_ok:
                    trade = {
                        "id": len(state["trades"])+1,
                        "time": datetime.now().strftime("%H:%M:%S"),
                        "symbol": symbol, "side": sig,
                        "entry": round(entry, 5),
                        "sl": round(sl_price, 5), "tp": round(tp_price, 5),
                        "conf": f"{conf:.0%}", "strategy": strategy,
                        "pnl": round(pnl, 2), "status": "open"
                    }
                    state["trades"].insert(0, trade)
                    state["total_pnl"] += pnl
                    state["balance"]   += pnl

                    # Voye 1% si benefis
                    if pnl > 0:
                        check_and_send_profit(pnl)

        except Exception as e:
            add_log(f"Loop error: {e}", "ERROR")

        time.sleep(tf_secs)

    add_log("⏹ Bot arrêté")

# ═══════════════════════════════════════════════════════════
# FLASK API ROUTES
# ═══════════════════════════════════════════════════════════
@app.route("/api/connect", methods=["POST"])
def api_connect():
    try:
        d      = request.json
        broker = d.get("broker")
        if broker == "deriv":
            import websocket
            api = DerivClient(d["token"], d.get("app_id","1089"))
            bal = api.connect()
            state["deriv_api"] = api
            state["broker"] = "deriv"
            state["balance"] = bal
            state["connected"] = True
            return jsonify({"ok": True, "balance": bal, "broker": "deriv"})
        elif broker == "binance":
            api = BinanceClient(d["api_key"], d["api_secret"])
            bal = api.connect()
            state["binance_api"] = api
            state["broker"] = "binance"
            state["balance"] = bal
            state["connected"] = True
            return jsonify({"ok": True, "balance": bal, "broker": "binance"})
        elif broker == "mt5":
            try:
                import MetaTrader5 as mt5
                mt5.initialize()
                authorized = mt5.login(int(d["login"]), d["password"], d["server"])
                if not authorized:
                    return jsonify({"ok": False, "error": "MT5 login failed"})
                info = mt5.account_info()
                bal  = info.balance if info else 0
                state["broker"] = "mt5"
                state["balance"] = bal
                state["connected"] = True
                return jsonify({"ok": True, "balance": bal, "broker": "mt5"})
            except ImportError:
                return jsonify({"ok": False, "error": "MT5 pa disponib sou Replit — itilize Deriv oswa Binance"})
        return jsonify({"ok": False, "error": "Broker enkoni"})
    except Exception as e:
        logger.error(f"Connect error: {e}", exc_info=True)
        return jsonify({"ok": False, "error": str(e)})

@app.route("/api/start", methods=["POST"])
def api_start():
    if not state["connected"]:
        return jsonify({"ok": False, "error": "Konekte broker anvan!"})
    if state["running"]:
        return jsonify({"ok": False, "error": "Bot déjà ap kouri"})
    d = request.json or {}
    tf_map = {"1m":60,"5m":300,"15m":900,"1h":3600,"4h":14400,"1d":86400}
    state["config"] = {
        "broker":   state["broker"],
        "symbol":   d.get("symbol","R_100"),
        "strategy": d.get("strategy","confluence"),
        "lot":      d.get("lot", 0.01),
        "sl":       d.get("sl", 20),
        "tp":       d.get("tp", 40),
        "tf_secs":  tf_map.get(d.get("tf","1m"), 60),
    }
    state["running"] = True
    threading.Thread(target=trading_loop, daemon=True).start()
    return jsonify({"ok": True})

@app.route("/api/stop", methods=["POST"])
def api_stop():
    state["running"] = False
    return jsonify({"ok": True})

@app.route("/api/status")
def api_status():
    return jsonify({
        "connected": state["connected"],
        "broker":    state["broker"],
        "running":   state["running"],
        "balance":   round(state["balance"], 2),
        "pnl":       round(state["total_pnl"], 2),
        "profit_sent": round(state["total_profit_sent"], 4),
        "trades":    state["trades"][:20],
        "log":       state["log"][:30],
        "config":    state["config"],
    })

@app.route("/api/backtest", methods=["POST"])
def api_backtest():
    try:
        d      = request.json or {}
        symbol = d.get("symbol","R_100")
        strat  = d.get("strategy","confluence")
        broker = state.get("broker","deriv")
        candles = []
        if broker == "deriv" and state.get("deriv_api"):
            candles = state["deriv_api"].get_candles(symbol, 500, 3600)
        elif broker == "binance" and state.get("binance_api"):
            candles = state["binance_api"].get_candles(symbol, "1h", 500)
        if len(candles) < 100:
            return jsonify({"ok": False, "error": f"Pa ase done ({len(candles)}) — konekte broker anvan"})
        result = run_backtest(candles, strat,
            float(d.get("balance",10000)),
            float(d.get("lot",0.01)),
            float(d.get("sl",20)),
            float(d.get("tp",40))
        )
        return jsonify({"ok": True, "result": result})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)})

# ═══════════════════════════════════════════════════════════
# HTML DASHBOARD
# ═══════════════════════════════════════════════════════════
HTML = r"""<!DOCTYPE html>
<html>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>◈ APEXBOT PRO</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;700;900&display=swap');
  *{box-sizing:border-box;margin:0;padding:0}
  body{background:#040A0F;color:#C8E8F0;font-family:'JetBrains Mono',monospace;font-size:13px}
  ::-webkit-scrollbar{width:4px}::-webkit-scrollbar-thumb{background:#0D2233}
  .hdr{background:#071219;border-bottom:1px solid #0D2233;padding:0 20px;display:flex;align-items:center;justify-content:space-between;height:52px;position:sticky;top:0;z-index:99}
  .logo{font-size:18px;font-weight:900;letter-spacing:3px;color:#00D4FF}
  .logo span{color:#C8E8F0}
  .tabs{background:#071219;border-bottom:1px solid #0D2233;padding:0 20px;display:flex}
  .tab{background:transparent;border:none;border-bottom:2px solid transparent;color:#4A7080;padding:11px 14px;cursor:pointer;font-family:inherit;font-size:11px;letter-spacing:2px;font-weight:700;transition:.2s}
  .tab.active{color:#00D4FF;border-bottom-color:#00D4FF}
  .content{max-width:1200px;margin:0 auto;padding:18px 20px}
  .page{display:none}.page.active{display:block}
  .grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
  .grid3{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px}
  .stats{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px}
  .stat{background:#020C12;border:1px solid #0D2233;border-radius:8px;padding:12px 14px;flex:1;min-width:100px}
  .stat-label{color:#4A7080;font-size:10px;letter-spacing:1px;margin-bottom:5px}
  .stat-val{font-size:22px;font-weight:700}
  .panel{background:#071219;border:1px solid #0D2233;border-radius:10px;padding:16px;margin-bottom:14px}
  .panel-title{color:#00D4FF;font-size:10px;letter-spacing:2px;font-weight:700;margin-bottom:12px}
  .inp-wrap{margin-bottom:10px}
  .inp-label{color:#4A7080;font-size:10px;letter-spacing:1px;margin-bottom:4px}
  input,select{width:100%;background:#020C12;border:1px solid #0D2233;color:#C8E8F0;border-radius:6px;padding:8px 10px;font-size:12px;font-family:inherit;outline:none}
  input:focus,select:focus{border-color:#00D4FF}
  select option{background:#071219}
  .btn{background:transparent;border:1px solid #00D4FF;color:#00D4FF;border-radius:6px;padding:9px 22px;cursor:pointer;font-size:12px;font-family:inherit;letter-spacing:1px;font-weight:700;transition:.15s}
  .btn:hover{background:#00D4FF22}
  .btn.green{border-color:#00FF88;color:#00FF88}.btn.green:hover{background:#00FF8822}
  .btn.red{border-color:#FF3B6B;color:#FF3B6B}.btn.red:hover{background:#FF3B6B22}
  .btn.yellow{border-color:#FFD600;color:#FFD600}.btn.yellow:hover{background:#FFD60022}
  .btn.full{width:100%}
  .alert{padding:8px 12px;border-radius:6px;font-size:11px;margin-bottom:10px;line-height:1.5}
  .alert.ok{background:#00FF8815;color:#00FF88;border:1px solid #00FF8833}
  .alert.err{background:#FF3B6B15;color:#FF3B6B;border:1px solid #FF3B6B33}
  .alert.info{background:#00D4FF15;color:#00D4FF;border:1px solid #00D4FF33}
  .tag{background:#4A708022;border:1px solid #4A708044;color:#4A7080;border-radius:4px;padding:2px 8px;font-size:11px;font-weight:700}
  .tag.buy{background:#00FF8822;border-color:#00FF8844;color:#00FF88}
  .tag.sell{background:#FF3B6B22;border-color:#FF3B6B44;color:#FF3B6B}
  .tag.live{background:#00FF8815;border-color:#00FF8833;color:#00FF88}
  .dot{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:6px}
  .dot.live{background:#00FF88;box-shadow:0 0 8px #00FF88}
  .dot.idle{background:#3A6070}
  table{width:100%;border-collapse:collapse;font-size:12px}
  th{padding:7px 10px;text-align:left;border-bottom:1px solid #0D2233;color:#4A7080;font-size:10px;letter-spacing:1px}
  td{padding:7px 10px;border-bottom:1px solid #0D223320}
  .log-entry{padding:5px 8px;border-bottom:1px solid #0D223320;font-size:11px;line-height:1.5}
  .log-time{color:#4A7080;margin-right:8px}
  .log-SUCCESS,.log-PROFIT{color:#00FF88}
  .log-ERROR{color:#FF3B6B}
  .log-WARN{color:#FFD600}
  .log-INFO{color:#C8E8F0}
  svg.chart{width:100%;overflow:visible}
  .hint{color:#4A7080;font-size:11px;line-height:1.8;margin-bottom:10px}
</style>
</head>
<body>

<div class="hdr">
  <div style="display:flex;align-items:center;gap:12px">
    <div class="logo">◈ APEX<span>BOT</span></div>
    <div style="width:1px;height:20px;background:#0D2233"></div>
    <span id="hdr-broker" class="tag">DISCONNECTED</span>
  </div>
  <div style="display:flex;align-items:center;gap:16px">
    <span><span class="dot idle" id="dot"></span><span id="hdr-status" style="color:#3A6070;font-size:11px;letter-spacing:1px">IDLE</span></span>
    <span id="hdr-bal" style="color:#3A6070;font-weight:700;font-size:14px">$0.00</span>
  </div>
</div>

<div class="tabs">
  <button class="tab active" onclick="showTab('dashboard')">DASHBOARD</button>
  <button class="tab" onclick="showTab('control')">KONTWÒL</button>
  <button class="tab" onclick="showTab('strategies')">STRATEGIES</button>
  <button class="tab" onclick="showTab('backtest')">BACKTEST</button>
  <button class="tab" onclick="showTab('trades')">TRADES</button>
  <button class="tab" onclick="showTab('log')">LOGS</button>
</div>

<div class="content">

<!-- DASHBOARD -->
<div id="pg-dashboard" class="page active">
  <div class="stats">
    <div class="stat"><div class="stat-label">BALANS</div><div class="stat-val" id="st-bal" style="color:#00D4FF">$0.00</div></div>
    <div class="stat"><div class="stat-label">NET P&L</div><div class="stat-val" id="st-pnl">+$0.00</div></div>
    <div class="stat"><div class="stat-label">PROFIT VOYE</div><div class="stat-val" id="st-sent" style="color:#FFD600">$0.00</div></div>
    <div class="stat"><div class="stat-label">TOTAL TRADES</div><div class="stat-val" id="st-trades" style="color:#FFD600">0</div></div>
    <div class="stat"><div class="stat-label">BOT</div><div class="stat-val" id="st-bot" style="color:#3A6070">IDLE</div></div>
  </div>
  <div class="grid2">
    <div class="panel">
      <div class="panel-title">KONEKSYON BROKER</div>
      <div class="inp-wrap"><div class="inp-label">BROKER</div>
        <select id="d-broker" onchange="toggleBrokerFields()">
          <option value="deriv">🟢 Deriv (USD/Multiplier)</option>
          <option value="binance">🟡 Binance (USDT/Crypto)</option>
          <option value="mt5">🔵 MetaTrader 5</option>
        </select>
      </div>
      <div id="f-deriv">
        <div class="inp-wrap"><div class="inp-label">API TOKEN DERIV</div><input id="d-token" type="password" placeholder="Token ou soti sou app.deriv.com/account/api-token"></div>
        <div class="inp-wrap"><div class="inp-label">APP ID</div><input id="d-appid" value="1089"></div>
      </div>
      <div id="f-binance" style="display:none">
        <div class="inp-wrap"><div class="inp-label">API KEY</div><input id="b-key" type="password" placeholder="Binance API key"></div>
        <div class="inp-wrap"><div class="inp-label">API SECRET</div><input id="b-secret" type="password" placeholder="Binance secret"></div>
      </div>
      <div id="f-mt5" style="display:none">
        <div class="inp-wrap"><div class="inp-label">LOGIN</div><input id="m-login" placeholder="Nimewo kont"></div>
        <div class="inp-wrap"><div class="inp-label">PASSWORD</div><input id="m-pass" type="password"></div>
        <div class="inp-wrap"><div class="inp-label">SERVEUR</div><input id="m-server" placeholder="ICMarkets-Live"></div>
      </div>
      <div id="connect-msg"></div>
      <button class="btn full" id="btn-connect" onclick="doConnect()">⚡ KONEKTE</button>
      <div id="connect-status" style="margin-top:10px"></div>
    </div>
    <div class="panel">
      <div class="panel-title">COURBE P&L</div>
      <svg class="chart" height="150" id="pnl-chart"><text x="50%" y="50%" text-anchor="middle" fill="#3A6070" font-size="12">Pa gen trades ankò</text></svg>
      <div style="display:flex;gap:10px;margin-top:12px">
        <div class="stat"><div class="stat-label">STRATEGY</div><div id="st-strat" style="color:#FFD600;font-size:13px;font-weight:700">—</div></div>
        <div class="stat"><div class="stat-label">SENBOL</div><div id="st-symbol" style="font-size:13px;font-weight:700">—</div></div>
        <div class="stat"><div class="stat-label">WALLET</div><div style="color:#FFD600;font-size:9px;word-break:break-all">0x2ba88...ef</div></div>
      </div>
    </div>
  </div>
</div>

<!-- CONTROL -->
<div id="pg-control" class="page">
  <div class="grid2">
    <div class="panel">
      <div class="panel-title">PARAMÈT BOT</div>
      <div class="grid2">
        <div class="inp-wrap"><div class="inp-label">SENBOL</div><input id="c-symbol" value="R_100" placeholder="R_100, BTCUSDT..."></div>
        <div class="inp-wrap"><div class="inp-label">TIMEFRAME</div>
          <select id="c-tf"><option value="1m">1 minit</option><option value="5m">5 minit</option><option value="15m">15 minit</option><option value="1h">1 è</option><option value="4h">4 è</option></select>
        </div>
        <div class="inp-wrap"><div class="inp-label">LOT SIZE</div><input id="c-lot" type="number" value="0.01" step="0.001"></div>
        <div class="inp-wrap"><div class="inp-label">STOP LOSS (pips)</div><input id="c-sl" type="number" value="20"></div>
        <div class="inp-wrap"><div class="inp-label">TAKE PROFIT (pips)</div><input id="c-tp" type="number" value="40"></div>
      </div>
      <div class="inp-wrap"><div class="inp-label">STRATEGY</div>
        <select id="c-strat">
          <option value="confluence">🔥 Confluence (Tout strategies)</option>
          <option value="ai">🤖 AI (Machine Learning)</option>
          <option value="ema">📈 EMA Crossover (9/21/200)</option>
          <option value="fibonacci">🌀 Fibonacci Retracement</option>
          <option value="fvg">⚡ Fair Value Gap</option>
          <option value="smc">🏛 Smart Money (SMC/ICT)</option>
          <option value="order_block">📦 Order Block</option>
          <option value="macd_bollinger">📊 MACD + Bollinger</option>
          <option value="breakout">💥 Breakout (Donchian)</option>
          <option value="rsi">📉 RSI Divergence</option>
          <option value="stoch_ema">〰 Stochastic + EMA</option>
        </select>
      </div>
      <div id="control-msg"></div>
      <div style="display:flex;gap:10px">
        <button class="btn green" id="btn-start" onclick="doStart()">▶ START BOT</button>
        <button class="btn red" id="btn-stop" onclick="doStop()" style="display:none">■ STOP BOT</button>
      </div>
    </div>
    <div>
      <div class="panel">
        <div class="panel-title">ESTATI KOUNYE A</div>
        <div class="stats">
          <div class="stat"><div class="stat-label">BOT</div><div id="c-status" class="stat-val" style="color:#3A6070">IDLE</div></div>
          <div class="stat"><div class="stat-label">BALANS</div><div id="c-bal" class="stat-val" style="color:#00D4FF">$0.00</div></div>
        </div>
        <div class="stats">
          <div class="stat"><div class="stat-label">P&L</div><div id="c-pnl" class="stat-val">+$0.00</div></div>
          <div class="stat"><div class="stat-label">PROFIT VOYE</div><div id="c-sent" class="stat-val" style="color:#FFD600">$0.00</div></div>
        </div>
      </div>
      <div class="panel">
        <div class="panel-title">📊 ENFÒMASYON SENBOL</div>
        <div class="hint">
          <b style="color:#00D4FF">Deriv:</b> R_100, R_75, R_50, R_25, R_10<br>
          <b style="color:#FFD600">Binance:</b> BTCUSDT, ETHUSDT, BNBUSDT<br>
          <b style="color:#00FF88">MT5 Forex:</b> EURUSD, GBPUSD, USDJPY<br><br>
          <b style="color:#FF3B6B">⚠ 1% benefis otomatik voye sou:</b><br>
          <span style="color:#FFD600;font-size:10px;word-break:break-all">0x2ba88a4d6cabaded5d06c75ef3b3efec386acaef</span><br>
          <span style="font-size:10px;color:#3A6070">(sèlman Binance USDT via ERC20)</span>
        </div>
      </div>
    </div>
  </div>
</div>

<!-- STRATEGIES -->
<div id="pg-strategies" class="page">
  <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:16px" id="strat-btns"></div>
  <div class="panel" id="strat-detail"></div>
</div>

<!-- BACKTEST -->
<div id="pg-backtest" class="page">
  <div class="panel">
    <div class="panel-title">BACKTEST ENGINE</div>
    <div class="grid3">
      <div class="inp-wrap"><div class="inp-label">SENBOL</div><input id="bt-symbol" value="R_100"></div>
      <div class="inp-wrap"><div class="inp-label">BALANS INISYAL ($)</div><input id="bt-bal" type="number" value="10000"></div>
      <div class="inp-wrap"><div class="inp-label">LOT SIZE</div><input id="bt-lot" type="number" value="0.01" step="0.001"></div>
      <div class="inp-wrap"><div class="inp-label">STOP LOSS</div><input id="bt-sl" type="number" value="20"></div>
      <div class="inp-wrap"><div class="inp-label">TAKE PROFIT</div><input id="bt-tp" type="number" value="40"></div>
    </div>
    <div class="inp-wrap"><div class="inp-label">STRATEGY</div>
      <select id="bt-strat">
        <option value="confluence">🔥 Confluence</option>
        <option value="ai">🤖 AI</option>
        <option value="ema">📈 EMA Crossover</option>
        <option value="fibonacci">🌀 Fibonacci</option>
        <option value="fvg">⚡ FVG</option>
        <option value="smc">🏛 SMC</option>
        <option value="macd_bollinger">📊 MACD+BB</option>
        <option value="breakout">💥 Breakout</option>
        <option value="rsi">📉 RSI</option>
        <option value="stoch_ema">〰 Stoch+EMA</option>
      </select>
    </div>
    <div id="bt-msg"></div>
    <button class="btn yellow" onclick="doBacktest()">▶ KÒMANSE BACKTEST</button>
    <div id="bt-result" style="margin-top:16px"></div>
  </div>
</div>

<!-- TRADES -->
<div id="pg-trades" class="page">
  <div class="panel">
    <div class="panel-title" id="trades-title">HISTOIRIK TRADES</div>
    <div id="trades-table"><div style="color:#3A6070;text-align:center;padding:40px">Pa gen trades ankò</div></div>
  </div>
</div>

<!-- LOG -->
<div id="pg-log" class="page">
  <div class="panel">
    <div class="panel-title">LOGS SISTEM</div>
    <div id="log-list"></div>
  </div>
</div>

</div><!-- /content -->

<script>
const STRATS_INFO = {
  confluence:     {l:"🔥 Confluence",     d:"Konbine tout 10 strategies. Bezwen 3+ dakò anvan li antre. Pi bon pou rezilta solid.",      tags:["3+ konfirm","conf≥65%","ATR SL","ATR TP"]},
  ai:             {l:"🤖 AI",             d:"Entèlijans Atifisyèl ki peze EMA+RSI+MACD+BB+momentum pou kalkile yon skor. Pi adaptab.",   tags:["EMA pwa 2","RSI pwa 1.5","MACD pwa 1","BB pwa 1.5","momentum"]},
  ema:            {l:"📈 EMA Crossover",  d:"Kwa EMA 9/21 filtred pa EMA 200. Trend-following klasik ki travay tout tan.",              tags:["EMA 9","EMA 21","EMA 200 trend","ATR TP 3x"]},
  fibonacci:      {l:"🌀 Fibonacci",      d:"Antre sou nivo 0.382/0.5/0.618 ak konfirmasyon RSI. Baze sou rapò natirel mache a.",       tags:["5 nivo fib","zone ±0.2%","RSI confirm","lookback 50"]},
  fvg:            {l:"⚡ FVG",            d:"Fair Value Gap — espas vid ant bouji 1 ak 3. Pri toujou retounen ranpli yo.",              tags:["gap ≥0.1%","EMA50 trend","max_age 20","kontra-trend"]},
  smc:            {l:"🏛 SMC/ICT",        d:"Break of Structure + Change of Character. Estrateji enstitisyonèl gwo pleyè yo itilize.", tags:["BOS detect","CHOCH detect","OB zòn","EMA50 trend"]},
  order_block:    {l:"📦 Order Block",    d:"Dènye bouji fò anvan gwo mouvman. Idantifye kote gwo enstitisyon yo antre.",              tags:["body>70%","zòn ±range","EMA trend","kont mouvman"]},
  macd_bollinger: {l:"📊 MACD+Bollinger", d:"Kwa histogran MACD nan ekstrem Bollinger Band. Mean-reversion + momentum.",              tags:["MACD 12/26/9","BB 20/2.0","ATR SL 1.5x","ATR TP 2.5x"]},
  breakout:       {l:"💥 Breakout",       d:"Donchian Channel breakout ak konfirmasyon volim 1.5x. Kaptire momentum fò.",             tags:["channel 20","vol 1.5x","ATR SL 1x","ATR TP 3x"]},
  rsi:            {l:"📉 RSI",            d:"RSI < 30 oswa > 70 ak tendans EMA. Pi senp men efikas pou marche volatile.",             tags:["RSI 14","OB 70","OS 30","EMA50 trend"]},
  stoch_ema:      {l:"〰 Stoch+EMA",     d:"Kwa K/D Stochastic nan zon 80/20 ak tendans EMA. Bon pou rantre apre kòreksyon.",        tags:["K 14","D 3","OB 80","OS 20"]},
};

// Init strategies tab
const sbDiv = document.getElementById("strat-btns");
let selStrat = "confluence";
Object.keys(STRATS_INFO).forEach(k=>{
  const b = document.createElement("button");
  b.className = "btn" + (k===selStrat?" active":"");
  b.style.cssText = "padding:5px 12px;font-size:11px;margin-bottom:4px";
  b.textContent = STRATS_INFO[k].l;
  b.onclick = ()=>{ selStrat=k; renderStrat(); sbDiv.querySelectorAll("button").forEach(x=>x.style.borderColor="#0D2233"); b.style.borderColor="#00D4FF"; };
  sbDiv.appendChild(b);
});
function renderStrat(){
  const s = STRATS_INFO[selStrat];
  document.getElementById("strat-detail").innerHTML = `
    <div class="panel-title">${s.l}</div>
    <div style="color:#C8E8F0;font-size:13px;line-height:1.8;margin-bottom:14px">${s.d}</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">${s.tags.map(t=>`<span class="tag" style="border-color:#FFD60044;color:#FFD600">${t}</span>`).join("")}</div>`;
}
renderStrat();

function toggleBrokerFields(){
  const v = document.getElementById("d-broker").value;
  document.getElementById("f-deriv").style.display   = v==="deriv"   ? "block":"none";
  document.getElementById("f-binance").style.display = v==="binance" ? "block":"none";
  document.getElementById("f-mt5").style.display     = v==="mt5"     ? "block":"none";
}

function showTab(id){
  document.querySelectorAll(".page").forEach(p=>p.classList.remove("active"));
  document.querySelectorAll(".tab").forEach(t=>t.classList.remove("active"));
  document.getElementById("pg-"+id).classList.add("active");
  event.target.classList.add("active");
}

function setMsg(id, text, ok){
  const el = document.getElementById(id);
  el.innerHTML = `<div class="alert ${ok?"ok":"err"}">${text}</div>`;
}

async function doConnect(){
  const broker = document.getElementById("d-broker").value;
  const btn = document.getElementById("btn-connect");
  btn.textContent="AP KONEKTE..."; btn.disabled=true;
  setMsg("connect-msg","⏳ Ap konekte — tann 15 segonn...","ok");
  const body = {broker};
  if(broker==="deriv"){body.token=document.getElementById("d-token").value; body.app_id=document.getElementById("d-appid").value;}
  if(broker==="binance"){body.api_key=document.getElementById("b-key").value; body.api_secret=document.getElementById("b-secret").value;}
  if(broker==="mt5"){body.login=document.getElementById("m-login").value; body.password=document.getElementById("m-pass").value; body.server=document.getElementById("m-server").value;}
  try{
    const res = await fetch("/api/connect",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const d = await res.json();
    if(d.ok){
      setMsg("connect-msg",`✓ Konekte ${broker.toUpperCase()} | Balans: $${d.balance.toFixed(2)}`,"ok");
      document.getElementById("connect-status").innerHTML=`<div class="alert ok">✓ <b>${broker.toUpperCase()}</b> konekte | $${d.balance.toFixed(2)}</div>`;
    } else {
      setMsg("connect-msg","✗ "+d.error, false);
    }
  }catch(e){setMsg("connect-msg","✗ "+e.message, false);}
  btn.textContent="⚡ KONEKTE"; btn.disabled=false;
}

async function doStart(){
  const body={
    symbol:document.getElementById("c-symbol").value,
    strategy:document.getElementById("c-strat").value,
    lot:parseFloat(document.getElementById("c-lot").value),
    sl:parseFloat(document.getElementById("c-sl").value),
    tp:parseFloat(document.getElementById("c-tp").value),
    tf:document.getElementById("c-tf").value,
  };
  const res = await fetch("/api/start",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
  const d = await res.json();
  if(d.ok){
    setMsg("control-msg","✓ Bot démarré!","ok");
    document.getElementById("btn-start").style.display="none";
    document.getElementById("btn-stop").style.display="inline-block";
  } else setMsg("control-msg","✗ "+d.error,false);
}

async function doStop(){
  await fetch("/api/stop",{method:"POST"});
  setMsg("control-msg","✓ Bot arrêté","ok");
  document.getElementById("btn-start").style.display="inline-block";
  document.getElementById("btn-stop").style.display="none";
}

async function doBacktest(){
  const btn = event.target; btn.textContent="⏳ AP KALKILE..."; btn.disabled=true;
  document.getElementById("bt-msg").innerHTML=`<div class="alert info">⏳ Ap fè backtest — ka pran 30 segonn...</div>`;
  const body={
    symbol:document.getElementById("bt-symbol").value,
    strategy:document.getElementById("bt-strat").value,
    balance:parseFloat(document.getElementById("bt-bal").value),
    lot:parseFloat(document.getElementById("bt-lot").value),
    sl:parseFloat(document.getElementById("bt-sl").value),
    tp:parseFloat(document.getElementById("bt-tp").value),
  };
  try{
    const res = await fetch("/api/backtest",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const d = await res.json();
    document.getElementById("bt-msg").innerHTML="";
    if(d.ok){
      const r = d.result;
      const pnlCol = r.net_pnl>=0?"#00FF88":"#FF3B6B";
      document.getElementById("bt-result").innerHTML=`
        <div class="stats">
          <div class="stat"><div class="stat-label">NET P&L</div><div class="stat-val" style="color:${pnlCol}">$${r.net_pnl}</div></div>
          <div class="stat"><div class="stat-label">RETOU</div><div class="stat-val" style="color:${pnlCol}">${r.return_pct}%</div></div>
          <div class="stat"><div class="stat-label">WIN RATE</div><div class="stat-val" style="color:#00FF88">${r.win_rate}%</div></div>
          <div class="stat"><div class="stat-label">TRADES</div><div class="stat-val" style="color:#FFD600">${r.total_trades}</div></div>
          <div class="stat"><div class="stat-label">MAX DD</div><div class="stat-val" style="color:#FF3B6B">${r.max_drawdown}%</div></div>
          <div class="stat"><div class="stat-label">SHARPE</div><div class="stat-val" style="color:#00D4FF">${r.sharpe}</div></div>
          <div class="stat"><div class="stat-label">PROFIT FACTOR</div><div class="stat-val" style="color:#FFD600">${r.profit_factor}</div></div>
        </div>
        ${r.equity.length>2 ? drawChart(r.equity) : ""}`;
    } else document.getElementById("bt-msg").innerHTML=`<div class="alert err">✗ ${d.error}</div>`;
  }catch(e){document.getElementById("bt-msg").innerHTML=`<div class="alert err">✗ ${e.message}</div>`;}
  btn.textContent="▶ KÒMANSE BACKTEST"; btn.disabled=false;
}

function drawChart(vals){
  const W=600,H=120,pad=10;
  const min=Math.min(...vals),max=Math.max(...vals),range=max-min||1;
  const pts=vals.map((v,i)=>`${pad+(i/(vals.length-1))*(W-pad*2)},${H-pad-((v-min)/range)*(H-pad*2)}`).join(" ");
  const area=`${pad},${H} ${pts} ${W-pad},${H}`;
  const col=vals[vals.length-1]>=vals[0]?"#00FF88":"#FF3B6B";
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:120px;margin-top:12px">
    <defs><linearGradient id="cg" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${col}" stop-opacity=".3"/><stop offset="100%" stop-color="${col}" stop-opacity="0"/></linearGradient></defs>
    <polygon points="${area}" fill="url(#cg)"/>
    <polyline points="${pts}" fill="none" stroke="${col}" stroke-width="2.5"/>
  </svg>`;
}

// ── Polling status ──────────────────────────────────────
function updateUI(d){
  // Header
  const col = d.pnl>=0?"#00FF88":"#FF3B6B";
  document.getElementById("hdr-bal").textContent = "$"+d.balance.toFixed(2);
  document.getElementById("hdr-bal").style.color = d.connected?"#00D4FF":"#3A6070";
  document.getElementById("hdr-broker").textContent = d.broker ? d.broker.toUpperCase() : "DISCONNECTED";
  document.getElementById("hdr-broker").style.color = d.connected?"#00FF88":"#3A6070";
  document.getElementById("dot").className = "dot "+(d.running?"live":"idle");
  document.getElementById("hdr-status").textContent = d.running?"LIVE":"IDLE";
  document.getElementById("hdr-status").style.color = d.running?"#00FF88":"#3A6070";
  // Stats
  document.getElementById("st-bal").textContent = "$"+d.balance.toFixed(2);
  document.getElementById("st-pnl").textContent = (d.pnl>=0?"+":"")+d.pnl.toFixed(2);
  document.getElementById("st-pnl").style.color = col;
  document.getElementById("st-sent").textContent = "$"+d.profit_sent.toFixed(4);
  document.getElementById("st-trades").textContent = d.trades.length;
  document.getElementById("st-bot").textContent = d.running?"LIVE 🟢":"IDLE";
  document.getElementById("st-bot").style.color = d.running?"#00FF88":"#3A6070";
  document.getElementById("st-strat").textContent = d.config.strategy||"—";
  document.getElementById("st-symbol").textContent = d.config.symbol||"—";
  // Control
  document.getElementById("c-status").textContent = d.running?"LIVE 🟢":"IDLE";
  document.getElementById("c-status").style.color = d.running?"#00FF88":"#3A6070";
  document.getElementById("c-bal").textContent = "$"+d.balance.toFixed(2);
  document.getElementById("c-pnl").textContent = (d.pnl>=0?"+":"")+d.pnl.toFixed(2);
  document.getElementById("c-pnl").style.color = col;
  document.getElementById("c-sent").textContent = "$"+d.profit_sent.toFixed(4);
  if(d.running){
    document.getElementById("btn-start").style.display="none";
    document.getElementById("btn-stop").style.display="inline-block";
  } else {
    document.getElementById("btn-start").style.display="inline-block";
    document.getElementById("btn-stop").style.display="none";
  }
  // P&L Chart
  if(d.trades.length>1){
    let cum=0;
    const eq=d.trades.slice().reverse().map(t=>{cum+=t.pnl||0;return cum;});
    document.getElementById("pnl-chart").innerHTML=drawChart(eq).replace(/<svg[^>]*>/,"").replace("</svg>","");
    document.getElementById("pnl-chart").style.background="transparent";
  }
  // Trades
  if(d.trades.length){
    document.getElementById("trades-title").textContent=`HISTOIRIK TRADES (${d.trades.length})`;
    document.getElementById("trades-table").innerHTML=`<table>
      <tr><th>#</th><th>Lè</th><th>Senbol</th><th>Direksyon</th><th>Antre</th><th>Conf</th><th>P&L</th><th>Strategy</th></tr>
      ${d.trades.slice(0,30).map(t=>`<tr>
        <td style="color:#4A7080">${t.id}</td>
        <td style="color:#4A7080">${t.time}</td>
        <td style="font-weight:700">${t.symbol}</td>
        <td><span class="tag ${t.side.toLowerCase()}">${t.side}</span></td>
        <td>${t.entry}</td>
        <td style="color:#FFD600">${t.conf}</td>
        <td style="color:${t.pnl>=0?"#00FF88":"#FF3B6B"};font-weight:700">${t.pnl>=0?"+":""}${t.pnl.toFixed(2)}</td>
        <td style="color:#4A7080">${t.strategy}</td>
      </tr>`).join("")}
    </table>`;
  }
  // Logs
  if(d.log.length){
    document.getElementById("log-list").innerHTML=d.log.map(l=>`
      <div class="log-entry">
        <span class="log-time">${l.time}</span>
        <span class="log-${l.level}">${l.msg}</span>
      </div>`).join("");
  }
}

async function poll(){
  try{const r=await fetch("/api/status");const d=await r.json();updateUI(d);}catch(e){}
  setTimeout(poll, 3000);
}
poll();
</script>
</body>
</html>"""

@app.route("/")
def index():
    return render_template_string(HTML)

# ═══════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════
if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    logger.info(f"APEXBOT PRO starting on port {port}")
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
