#!/usr/bin/env python3
"""
AMD Kill Zone Scanner
─────────────────────────────────────────────────────────────────────────────
Run:   python scanner.py
Then:  Open http://localhost:5010 in your browser

Scans all instruments for AMD phase status and readiness for entry.
Uses yfinance for market data (15-minute candles + 1H for HTF bias).
─────────────────────────────────────────────────────────────────────────────
"""

import sys
import json
import webbrowser
import threading
import time
import warnings
from datetime import datetime
warnings.filterwarnings('ignore')

# ── Dependency check ──────────────────────────────────────────────────────────
missing = []
try:
    import yfinance as yf
except ImportError:
    missing.append('yfinance')
try:
    import pandas as pd
    import numpy as np
except ImportError:
    missing.append('pandas numpy')
try:
    from flask import Flask, jsonify, render_template_string, request
except ImportError:
    missing.append('flask')
try:
    import pytz
except ImportError:
    missing.append('pytz')

if missing:
    print(f"Missing packages: {', '.join(missing)}")
    print(f"Run: pip install {' '.join(missing)}")
    sys.exit(1)

app = Flask(__name__)
AEST = pytz.timezone('Australia/Sydney')

# ── Instrument Configuration ──────────────────────────────────────────────────
INSTRUMENTS = {
    'US30':   {'ticker': 'YM=F',     'name': 'US30',     'label': 'Dow Futures',    'sessions': ['ny'],              'type': 'index',  'dec': 0},
    'NAS100': {'ticker': 'NQ=F',     'name': 'NAS100',   'label': 'Nasdaq Futures', 'sessions': ['ny'],              'type': 'index',  'dec': 2},
    'SPX500': {'ticker': 'ES=F',     'name': 'SPX500',   'label': 'S&P Futures',    'sessions': ['ny'],              'type': 'index',  'dec': 2},
    'GOLD':   {'ticker': 'GC=F',     'name': 'Gold',     'label': 'XAU/USD',        'sessions': ['london', 'ny'],    'map': ['asian'],  'type': 'metal',  'dec': 2},
    'SILVER': {'ticker': 'SI=F',     'name': 'Silver',   'label': 'XAG/USD',        'sessions': ['ny'],              'type': 'metal',  'dec': 3},
    'EURUSD': {'ticker': 'EURUSD=X', 'name': 'EUR/USD',  'label': 'Euro/Dollar',    'sessions': ['london'],          'map': ['asian'],  'type': 'forex',  'dec': 5},
    'GBPUSD': {'ticker': 'GBPUSD=X', 'name': 'GBP/USD',  'label': 'Cable',          'sessions': ['london'],          'type': 'forex',  'dec': 5},
    'USDJPY': {'ticker': 'USDJPY=X', 'name': 'USD/JPY',  'label': 'Dollar/Yen',     'sessions': ['asian'],           'type': 'forex',  'dec': 3},
    'AUDJPY': {'ticker': 'AUDJPY=X', 'name': 'AUD/JPY',  'label': 'Aussie/Yen',    'sessions': ['asian'],           'type': 'forex',  'dec': 3},
    'NZDJPY': {'ticker': 'NZDJPY=X', 'name': 'NZD/JPY',  'label': 'Kiwi/Yen',      'sessions': ['asian'],           'type': 'forex',  'dec': 3},
    'AUDUSD': {'ticker': 'AUDUSD=X', 'name': 'AUD/USD',  'label': 'Aussie/Dollar',  'sessions': ['asian'],           'type': 'forex',  'dec': 5},
    'BTC':    {'ticker': 'BTC-USD',  'name': 'BTC/USD',  'label': 'Bitcoin',        'sessions': ['asian'],           'type': 'crypto', 'dec': 0},
    'ETH':    {'ticker': 'ETH-USD',  'name': 'ETH/USD',  'label': 'Ethereum',       'sessions': ['asian'],           'type': 'crypto', 'dec': 2},
}

SESSION_META = {
    'asian':  {'name': 'Asian Session',    'aest': '9:00 AM – 6:00 PM',  'color': '#3b82f6'},
    'london': {'name': 'London Kill Zone', 'aest': '5:00 PM – 8:00 PM',  'color': '#e8af34'},
    'ny':     {'name': 'NY Kill Zone',     'aest': '10:30 PM – 1:00 AM', 'color': '#00c26a'},
    'none':   {'name': 'Between Sessions', 'aest': 'No active session',   'color': '#6b7a96'},
}

PHASE_META = {
    'NO_DATA':           {'label': 'No Data',           'color': '#6b7a96', 'icon': '—'},
    'ERROR':             {'label': 'Error',              'color': '#f04358', 'icon': '✕'},
    'NO_STRUCTURE':      {'label': 'No Structure',       'color': '#6b7a96', 'icon': '≈'},
    'ACCUMULATING':      {'label': 'Accumulating',       'color': '#3b82f6', 'icon': '▦'},
    'SWEEP_IN_PROGRESS': {'label': 'Sweep In Progress',  'color': '#f59e0b', 'icon': '⚡'},
    'SWEEP_DETECTED':    {'label': 'Sweep Detected',     'color': '#f59e0b', 'icon': '⚡'},
    'WATCH_ENTRY':       {'label': 'Watch Entry',        'color': '#e8af34', 'icon': '👁'},
    'SETUP_READY':       {'label': 'Setup Ready',        'color': '#00c26a', 'icon': '✓'},
}

# ── Session Detection ─────────────────────────────────────────────────────────
def get_sessions():
    now = datetime.now(AEST)
    h = now.hour + now.minute / 60
    s = []
    if 9.0 <= h < 18.0:
        s.append('asian')
    if 17.0 <= h < 20.0:
        s.append('london')
    if h >= 22.5 or h < 1.0:
        s.append('ny')
    return s or ['none']

def get_next_session():
    now = datetime.now(AEST)
    h = now.hour + now.minute / 60
    if h < 9.0:
        mins = int((9.0 - h) * 60)
        return f"Asian opens in {mins // 60}h {mins % 60}m"
    if h < 17.0:
        mins = int((17.0 - h) * 60)
        return f"London KZ opens in {mins // 60}h {mins % 60}m"
    if h < 22.5:
        mins = int((22.5 - h) * 60)
        return f"NY KZ opens in {mins // 60}h {mins % 60}m"
    return ""

# ── Technical Analysis ────────────────────────────────────────────────────────
def calc_atr(df, p=14):
    h, l, c = df['High'], df['Low'], df['Close']
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=p, adjust=False).mean()

def find_fvgs(df, lookback=20):
    """3-candle Fair Value Gaps"""
    fvgs = []
    d = df.tail(lookback + 2).reset_index(drop=True)
    for i in range(1, len(d) - 1):
        p, n = d.iloc[i - 1], d.iloc[i + 1]
        if p['High'] < n['Low']:  # Bullish FVG
            fvgs.append({'type': 'bull', 'high': float(n['Low']), 'low': float(p['High']), 'age': len(d) - i})
        elif p['Low'] > n['High']:  # Bearish FVG
            fvgs.append({'type': 'bear', 'high': float(p['Low']), 'low': float(n['High']), 'age': len(d) - i})
    return sorted(fvgs, key=lambda x: x['age'])[:3]

def find_order_blocks(df, lookback=25):
    """Last bullish and bearish order blocks"""
    obs = []
    d = df.tail(lookback).reset_index(drop=True)
    for i in range(len(d) - 2):
        c, nx = d.iloc[i], d.iloc[i + 1]
        if c['Close'] < c['Open'] and nx['Close'] > c['High']:  # Bullish OB
            obs.append({'type': 'bull', 'high': float(c['High']), 'low': float(c['Low']), 'age': len(d) - i})
        elif c['Close'] > c['Open'] and nx['Close'] < c['Low']:  # Bearish OB
            obs.append({'type': 'bear', 'high': float(c['High']), 'low': float(c['Low']), 'age': len(d) - i})
    return obs[-2:] if obs else []

def detect_equal_levels(values, tolerance):
    """Check if 2+ values cluster at the same level"""
    clusters = []
    vals = sorted(values)
    for i in range(len(vals)):
        group = [vals[i]]
        for j in range(i + 1, len(vals)):
            if abs(vals[j] - vals[i]) <= tolerance:
                group.append(vals[j])
        if len(group) >= 2:
            clusters.append(round(float(np.mean(group)), 6))
    # Deduplicate
    unique = []
    for c in clusters:
        if not any(abs(c - u) <= tolerance for u in unique):
            unique.append(c)
    return unique

# ── AMD Phase Detection ───────────────────────────────────────────────────────
def scan_instrument(key):
    cfg = INSTRUMENTS[key]
    result = {
        'key': key, 'name': cfg['name'], 'label': cfg['label'],
        'type': cfg['type'], 'sessions': cfg['sessions'],
        'map': cfg.get('map', []),
        'phase': 'NO_DATA', 'score': 0, 'readiness': 0,
        'direction': 'NEUTRAL', 'grade': '—',
        'htf_bias': 'NEUTRAL', 'htf_trend': '',
        'current_price': None, 'price_fmt': None,
        'range_high': None, 'range_low': None,
        'range_atr_mult': None, 'range_pips': None,
        'atr': None,
        'equal_highs': [], 'equal_lows': [],
        'sweep_detected': False, 'sweep_direction': None, 'sweep_price': None,
        'sweeping_now': False,
        'bos_detected': False,
        'fvgs': [], 'order_blocks': [],
        'confluence_score': 0,
        'confluence_items': [],
        'error': None, 'note': '',
    }

    dec = cfg.get('dec', 5)

    try:
        t = yf.Ticker(cfg['ticker'])
        df15 = t.history(period='5d', interval='15m', auto_adjust=True)
        df1h = t.history(period='60d', interval='1h', auto_adjust=True)

        if df15.empty or len(df15) < 20:
            result['note'] = 'Market closed or no 15M data available'
            return result

        df15 = df15[['Open', 'High', 'Low', 'Close', 'Volume']].dropna()
        df1h = df1h[['Open', 'High', 'Low', 'Close', 'Volume']].dropna() if not df1h.empty else None

        price = float(df15['Close'].iloc[-1])
        result['current_price'] = price
        result['price_fmt'] = f"{price:,.{dec}f}"

        atr_series = calc_atr(df15)
        atr = float(atr_series.iloc[-1])
        result['atr'] = round(atr, max(dec, 4))

        # ── HTF Bias (1H proxy for 4H) ────────────────────────────────
        if df1h is not None and len(df1h) >= 50:
            sma20 = float(df1h['Close'].rolling(20).mean().iloc[-1])
            sma50 = float(df1h['Close'].rolling(50).mean().iloc[-1])
            last  = float(df1h['Close'].iloc[-1])
            prev  = float(df1h['Close'].iloc[-5])
            if last > sma20 and sma20 > sma50:
                result['htf_bias'] = 'BULLISH'
                result['htf_trend'] = '↑ Above 20 & 50 SMA'
            elif last < sma20 and sma20 < sma50:
                result['htf_bias'] = 'BEARISH'
                result['htf_trend'] = '↓ Below 20 & 50 SMA'
            elif last > sma20:
                result['htf_bias'] = 'BULLISH'
                result['htf_trend'] = '↑ Above 20 SMA'
            elif last < sma20:
                result['htf_bias'] = 'BEARISH'
                result['htf_trend'] = '↓ Below 20 SMA'
            else:
                result['htf_bias'] = 'RANGING'
                result['htf_trend'] = '↔ Ranging'

        # ── Accumulation Range (last 20 candles = 5hrs on 15M) ────────
        LOOK = 20
        rng = df15.tail(LOOK)
        rh = float(rng['High'].max())
        rl = float(rng['Low'].min())
        rs = rh - rl
        result['range_high'] = round(rh, dec)
        result['range_low']  = round(rl, dec)
        result['range_atr_mult'] = round(rs / atr, 2) if atr > 0 else 99

        # Candles inside range (quality)
        tol = atr * 0.1
        inside = ((rng['High'] <= rh + tol) & (rng['Low'] >= rl - tol)).sum()
        quality = inside / LOOK

        is_tight   = rs < atr * 2.5 and quality >= 0.6
        is_v_tight = rs < atr * 1.5 and quality >= 0.72

        # Equal highs / equal lows
        eq_hi_tol = atr * 0.25
        eq_lo_tol = atr * 0.25
        eq_highs = detect_equal_levels(rng['High'].values, eq_hi_tol)
        eq_lows  = detect_equal_levels(rng['Low'].values, eq_lo_tol)
        result['equal_highs'] = [round(v, dec) for v in eq_highs[:3]]
        result['equal_lows']  = [round(v, dec) for v in eq_lows[:3]]

        # ── Sweep Detection (last 6 candles) ──────────────────────────
        pre  = df15.tail(LOOK + 6).head(LOOK)
        prh  = float(pre['High'].max())
        prl  = float(pre['Low'].min())
        rec6 = df15.tail(6)

        bull_sweep = bear_sweep = False
        sweep_px = None

        for _, row in rec6.iterrows():
            if row['Low'] < prl and row['Close'] > prl:
                bull_sweep = True; sweep_px = float(row['Low'])
            if row['High'] > prh and row['Close'] < prh:
                bear_sweep = True; sweep_px = float(row['High'])

        result['sweep_detected']  = bull_sweep or bear_sweep
        result['sweeping_now']    = (price > rh * 1.001) or (price < rl * 0.999)

        if bull_sweep:
            result['sweep_direction'] = 'BULL'
            result['sweep_price'] = round(sweep_px, dec)
        elif bear_sweep:
            result['sweep_direction'] = 'BEAR'
            result['sweep_price'] = round(sweep_px, dec)

        # ── BOS Detection (post-sweep structure break) ─────────────────
        bos = False
        direction = 'NEUTRAL'
        post3 = df15.tail(3)

        if bull_sweep:
            swing_high = float(df15.tail(12).head(9)['High'].max())
            if float(post3['Close'].max()) > swing_high:
                bos = True; direction = 'BULL'
            else:
                direction = 'BULL'  # Bias set even without confirmed BOS

        if bear_sweep:
            swing_low = float(df15.tail(12).head(9)['Low'].min())
            if float(post3['Close'].min()) < swing_low:
                bos = True; direction = 'BEAR'
            else:
                direction = 'BEAR'

        if result['sweeping_now']:
            direction = 'BULL' if price < rl else 'BEAR'

        result['bos_detected'] = bos
        result['direction']    = direction

        # ── FVGs ──────────────────────────────────────────────────────
        fvgs = find_fvgs(df15)
        result['fvgs'] = [{'type': f['type'],
                           'high': round(f['high'], dec),
                           'low':  round(f['low'],  dec),
                           'age':  f['age']} for f in fvgs]
        recent_fvg = any(f['age'] <= 6 for f in fvgs)

        # ── Order Blocks ───────────────────────────────────────────────
        obs = find_order_blocks(df15)
        result['order_blocks'] = [{'type': o['type'],
                                   'high': round(o['high'], dec),
                                   'low':  round(o['low'],  dec)} for o in obs]

        # ── AMD Score ─────────────────────────────────────────────────
        score = 0.0
        phase = 'NO_STRUCTURE'
        cf    = []  # confluence items

        if is_tight:
            score = 1.0; phase = 'ACCUMULATING'
            cf.append({'ok': True, 'text': 'Tight accumulation range forming'})
        else:
            cf.append({'ok': False, 'text': 'No tight range — price trending or choppy'})

        if is_v_tight:
            score = 2.0
            cf.append({'ok': True, 'text': 'Very tight range — strong accumulation'})

        if eq_highs:
            score = min(score + 0.4, 2.5)
            cf.append({'ok': True, 'text': f'Equal highs at {result["equal_highs"][0]} — buy-side liquidity'})
        if eq_lows:
            score = min(score + 0.4, 2.5)
            cf.append({'ok': True, 'text': f'Equal lows at {result["equal_lows"][0]} — sell-side liquidity'})

        if result['sweeping_now']:
            score = max(score, 2.5); phase = 'SWEEP_IN_PROGRESS'
            side = 'below range' if price < rl else 'above range'
            cf.append({'ok': True, 'text': f'Sweep in progress — price {side}'})

        if bull_sweep or bear_sweep:
            score = max(score, 3.0); phase = 'SWEEP_DETECTED'
            cf.append({'ok': True, 'text': f'Liquidity sweep confirmed ({result["sweep_direction"]} setup)'})

        if recent_fvg:
            score = min(score + 0.3, 3.5)
            cf.append({'ok': True, 'text': 'Recent FVG present — potential entry zone'})
        else:
            cf.append({'ok': False, 'text': 'No recent FVG — watch for imbalance after sweep'})

        if obs:
            score = min(score + 0.2, 3.8)
            cf.append({'ok': True, 'text': f'Order block present ({obs[-1]["type"].upper()}) — confluence entry'})

        if (bull_sweep or bear_sweep) and recent_fvg:
            phase = 'WATCH_ENTRY'

        if bos:
            score = 4.0; phase = 'SETUP_READY'
            cf.append({'ok': True, 'text': 'Break of Structure confirmed — distribution active'})
        elif bull_sweep or bear_sweep:
            cf.append({'ok': False, 'text': 'Waiting for BOS confirmation on 5M'})

        # HTF alignment
        htf = result['htf_bias']
        htf_aligned = (htf == 'BULLISH' and direction == 'BULL') or \
                      (htf == 'BEARISH' and direction == 'BEAR')
        if htf_aligned and score >= 2.0:
            score = min(score + 0.3, 4.0)
            cf.append({'ok': True, 'text': f'HTF bias {htf} aligns with {direction} setup'})
        elif htf != 'NEUTRAL' and score >= 2.0:
            cf.append({'ok': False, 'text': f'HTF bias {htf} — trades against direction, reduce size'})

        result['score']    = round(score, 1)
        result['phase']    = phase
        result['readiness'] = int((score / 4) * 100)
        result['confluence_items'] = cf

        g = result['readiness']
        result['grade'] = 'A+' if g >= 90 else ('A' if g >= 70 else ('B' if g >= 50 else '—'))

        # ── Trade Plan (Watch Entry + Setup Ready only) ────────────────
        result['trade_plan'] = None
        if phase in ('WATCH_ENTRY', 'SETUP_READY') and (bull_sweep or bear_sweep) and sweep_px:
            tp = {}
            fvg_list = result['fvgs']

            if bull_sweep:  # Swept lows → expect price to go UP
                bull_fvgs = [f for f in fvg_list if f['type'] == 'bull']
                if bull_fvgs:
                    fvg = bull_fvgs[0]
                    entry_low  = fvg['low']
                    entry_high = fvg['high']
                else:
                    entry_low  = round(sweep_px + (rh - sweep_px) * 0.236, dec)
                    entry_high = round(sweep_px + (rh - sweep_px) * 0.5,   dec)
                entry_mid = round((entry_low + entry_high) / 2, dec)
                sl        = round(sweep_px - atr * 0.5, dec)
                sl_dist   = abs(entry_mid - sl)
                tp1       = round(entry_mid + sl_dist * 2, dec)
                tp2       = round(entry_mid + sl_dist * 3, dec)
                action    = 'BUY'

            else:  # Swept highs → expect price to go DOWN
                bear_fvgs = [f for f in fvg_list if f['type'] == 'bear']
                if bear_fvgs:
                    fvg = bear_fvgs[0]
                    entry_low  = fvg['low']
                    entry_high = fvg['high']
                else:
                    entry_low  = round(sweep_px - (sweep_px - rl) * 0.5,   dec)
                    entry_high = round(sweep_px - (sweep_px - rl) * 0.236, dec)
                entry_mid = round((entry_low + entry_high) / 2, dec)
                sl        = round(sweep_px + atr * 0.5, dec)
                sl_dist   = abs(sl - entry_mid)
                tp1       = round(entry_mid - sl_dist * 2, dec)
                tp2       = round(entry_mid - sl_dist * 3, dec)
                action    = 'SELL'

            grade_val = result['grade']
            risk_pct  = 1.0 if grade_val == 'A+' else (0.75 if grade_val == 'A' else 0.5)
            risk_usd  = int(risk_pct / 100 * 50000)

            result['trade_plan'] = {
                'action':      action,
                'entry_low':   entry_low,
                'entry_high':  entry_high,
                'entry_mid':   entry_mid,
                'sl':          sl,
                'sl_dist':     round(sl_dist, dec),
                'tp1':         tp1,
                'tp2':         tp2,
                'risk_pct':    risk_pct,
                'risk_usd':    risk_usd,
                'htf_conflict': (htf not in ('NEUTRAL',)) and not htf_aligned,
            }

    except Exception as e:
        result['error'] = str(e)
        result['phase'] = 'ERROR'
        result['note']  = f'Error: {e}'

    return result

# ── Flask Routes ──────────────────────────────────────────────────────────────
@app.route('/')
def index():
    return render_template_string(HTML)

@app.route('/api/scan')
def api_scan():
    sessions = get_sessions()
    now = datetime.now(AEST)
    results = {}
    for k in INSTRUMENTS:
        results[k] = scan_instrument(k)
    return jsonify({
        'timestamp': now.strftime('%I:%M:%S %p'),
        'timestamp24': now.strftime('%H:%M:%S'),
        'date': now.strftime('%A, %d %b %Y'),
        'sessions': sessions,
        'session_meta': {s: SESSION_META.get(s, SESSION_META['none']) for s in sessions},
        'next_session': get_next_session(),
        'instruments': results,
        'phase_meta': PHASE_META,
    })

@app.route('/api/scan/<key>')
def api_scan_one(key):
    if key not in INSTRUMENTS:
        return jsonify({'error': 'Unknown instrument'}), 404
    return jsonify(scan_instrument(key))

# ── HTML Dashboard ─────────────────────────────────────────────────────────────
HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>AMD Kill Zone Scanner</title>
<link href="https://api.fontshare.com/v2/css?f[]=cabinet-grotesk@700,800&f[]=satoshi@400,500,700&display=swap" rel="stylesheet"/>
<link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600&display=swap" rel="stylesheet"/>
<style>
:root {
  --bg:#080b0f; --surface:#0d1117; --surface2:#111620; --surface3:#161c27;
  --border:#1e2632; --text:#d4dbe8; --muted:#6b7a96; --faint:#2e3a52;
  --green:#00c26a; --green-glow:rgba(0,194,106,.15); --green-dim:#003d22;
  --gold:#e8af34; --gold-glow:rgba(232,175,52,.12);
  --blue:#3b82f6; --red:#f04358; --orange:#f59e0b;
  --font-d:'Cabinet Grotesk',sans-serif; --font-b:'Satoshi',sans-serif;
  --font-m:'JetBrains Mono',monospace;
  --r:.5rem; --r2:.75rem; --r3:1rem; --r-full:9999px;
  --ease:180ms cubic-bezier(.16,1,.3,1);
}
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
html{-webkit-font-smoothing:antialiased;scroll-behavior:smooth}
body{background:var(--bg);color:var(--text);font-family:var(--font-b);font-size:.9375rem;min-height:100vh;line-height:1.5}
button{cursor:pointer;background:none;border:none;font:inherit;color:inherit}
a{color:var(--green);text-decoration:none}
/* ── NAV ── */
.nav{position:sticky;top:0;z-index:100;background:rgba(8,11,15,.92);
  backdrop-filter:blur(16px);border-bottom:1px solid var(--border);
  display:flex;align-items:center;gap:1rem;padding:.75rem 1.5rem;flex-wrap:wrap}
.nav-logo{display:flex;align-items:center;gap:.6rem;font-family:var(--font-d);
  font-weight:800;font-size:1.05rem;letter-spacing:-.02em}
.nav-logo svg{flex-shrink:0}
.accent{color:var(--green)}
.clock{font-family:var(--font-m);font-size:.8rem;color:var(--muted);margin-left:auto}
.clock strong{color:var(--text)}
/* ── SESSION BAR ── */
.session-bar{padding:.75rem 1.5rem;display:flex;align-items:center;gap:.75rem;
  flex-wrap:wrap;border-bottom:1px solid var(--border);background:var(--surface)}
.session-pill{font-family:var(--font-m);font-size:.72rem;font-weight:600;
  letter-spacing:.06em;padding:.3rem .9rem;border-radius:var(--r-full);
  border:1px solid transparent;transition:all var(--ease);cursor:pointer}
.session-pill.active{background:rgba(0,194,106,.12);border-color:rgba(0,194,106,.35);color:var(--green)}
.session-pill.london-active{background:rgba(232,175,52,.12);border-color:rgba(232,175,52,.35);color:var(--gold)}
.session-pill.asian-active{background:rgba(59,130,246,.12);border-color:rgba(59,130,246,.35);color:var(--blue)}
.session-pill.inactive{color:var(--muted);border-color:var(--border)}
.session-pill.filter-active{box-shadow:0 0 0 2px currentColor}
.next-session{font-size:.8rem;color:var(--muted);margin-left:auto;font-family:var(--font-m)}
/* ── SCAN BUTTON ── */
.scan-btn{background:var(--green);color:#000;font-weight:700;font-size:.85rem;
  padding:.5rem 1.4rem;border-radius:var(--r-full);letter-spacing:.02em;
  transition:all var(--ease);display:flex;align-items:center;gap:.5rem}
.scan-btn:hover{background:#00e07a;transform:translateY(-1px)}
.scan-btn:disabled{opacity:.5;cursor:not-allowed;transform:none}
.scan-btn .spin{animation:spin 1s linear infinite;display:none}
.scan-btn.loading .spin{display:inline-block}
.scan-btn.loading .scan-icon{display:none}
@keyframes spin{to{transform:rotate(360deg)}}
/* ── MAIN ── */
.main{max-width:1280px;margin:0 auto;padding:1.25rem 1.5rem}
/* ── SUMMARY ROW ── */
.summary{display:flex;gap:.75rem;flex-wrap:wrap;margin-bottom:1.5rem}
.summary-card{background:var(--surface);border:1px solid var(--border);
  border-radius:var(--r2);padding:.75rem 1.25rem;display:flex;
  flex-direction:column;gap:.2rem;min-width:120px}
.sc-label{font-family:var(--font-m);font-size:.68rem;letter-spacing:.08em;color:var(--muted)}
.sc-val{font-family:var(--font-m);font-weight:700;font-size:1.1rem}
.sc-val.green{color:var(--green)}.sc-val.gold{color:var(--gold)}.sc-val.blue{color:var(--blue)}.sc-val.red{color:var(--red)}
/* ── GRID ── */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:1rem}
/* ── INSTRUMENT CARD ── */
.card{background:var(--surface);border:1px solid var(--border);
  border-radius:var(--r3);overflow:hidden;
  transition:border-color var(--ease),box-shadow var(--ease)}
.card:hover{border-color:rgba(255,255,255,.12)}
.card.setup-ready{border-color:var(--green);box-shadow:0 0 24px var(--green-glow)}
.card.watch-entry{border-color:var(--gold)}
.card.hidden{display:none}
/* Card header */
.card-head{display:flex;align-items:flex-start;gap:.75rem;padding:1rem 1rem .75rem}
.type-icon{width:36px;height:36px;border-radius:var(--r);display:flex;
  align-items:center;justify-content:center;font-size:1rem;flex-shrink:0}
.icon-index{background:rgba(59,130,246,.15);color:var(--blue)}
.icon-metal{background:rgba(232,175,52,.15);color:var(--gold)}
.icon-forex{background:rgba(0,194,106,.12);color:var(--green)}
.icon-crypto{background:rgba(139,92,246,.15);color:#a78bfa}
.card-title{flex:1;min-width:0}
.card-name{font-family:var(--font-d);font-weight:800;font-size:1rem;letter-spacing:-.02em;line-height:1.2}
.card-label{font-family:var(--font-m);font-size:.7rem;color:var(--muted);margin-top:.1rem}
.card-price{font-family:var(--font-m);font-weight:600;font-size:.95rem;white-space:nowrap}
/* Phase badge */
.phase-badge{display:inline-flex;align-items:center;gap:.3rem;
  font-family:var(--font-m);font-size:.68rem;font-weight:600;letter-spacing:.04em;
  padding:.25rem .6rem;border-radius:var(--r-full);border:1px solid}
.phase-no-data,.phase-error,.phase-no-structure{background:rgba(107,122,150,.1);border-color:rgba(107,122,150,.25);color:var(--muted)}
.phase-accumulating{background:rgba(59,130,246,.1);border-color:rgba(59,130,246,.3);color:var(--blue)}
.phase-sweep-in-progress,.phase-sweep-detected{background:rgba(245,158,11,.1);border-color:rgba(245,158,11,.3);color:var(--orange)}
.phase-watch-entry{background:rgba(232,175,52,.1);border-color:rgba(232,175,52,.3);color:var(--gold)}
.phase-setup-ready{background:rgba(0,194,106,.15);border-color:rgba(0,194,106,.4);color:var(--green)}
/* AMD progress bar */
.amd-bar-wrap{padding:0 1rem .75rem}
.amd-phases{display:flex;gap:3px;height:6px;border-radius:4px;overflow:hidden;margin-bottom:.4rem}
.amd-seg{flex:1;background:var(--faint);border-radius:2px;transition:background .4s}
.amd-seg.active-blue{background:var(--blue)}
.amd-seg.active-gold{background:var(--gold)}
.amd-seg.active-green{background:var(--green)}
.amd-labels{display:flex;justify-content:space-between;font-family:var(--font-m);font-size:.62rem;color:var(--muted)}
/* Readiness meter */
.readiness-wrap{display:flex;align-items:center;gap:.75rem;padding:0 1rem .75rem}
.readiness-bar-outer{flex:1;height:8px;background:var(--faint);border-radius:var(--r-full);overflow:hidden}
.readiness-bar-inner{height:100%;border-radius:var(--r-full);transition:width .6s cubic-bezier(.16,1,.3,1)}
.bar-0{background:var(--muted);width:0}
.bar-low{background:var(--muted)}
.bar-mid{background:var(--blue)}
.bar-watch{background:var(--gold)}
.bar-ready{background:var(--green);box-shadow:0 0 8px var(--green-glow)}
.readiness-pct{font-family:var(--font-m);font-weight:700;font-size:.8rem;min-width:2.5rem;text-align:right}
.grade-chip{font-family:var(--font-m);font-size:.68rem;font-weight:700;
  padding:.15rem .5rem;border-radius:var(--r-full);background:var(--surface2);
  border:1px solid var(--border);min-width:2rem;text-align:center}
.grade-aplus{background:rgba(0,194,106,.15);border-color:rgba(0,194,106,.4);color:var(--green)}
.grade-a{background:rgba(232,175,52,.12);border-color:rgba(232,175,52,.35);color:var(--gold)}
.grade-b{background:rgba(59,130,246,.1);border-color:rgba(59,130,246,.3);color:var(--blue)}
/* Direction + HTF */
.meta-row{display:flex;align-items:center;gap:.5rem;padding:0 1rem .75rem;flex-wrap:wrap}
.dir-chip{font-family:var(--font-m);font-size:.7rem;font-weight:700;
  padding:.2rem .65rem;border-radius:var(--r-full)}
.dir-bull{background:rgba(0,194,106,.12);color:var(--green);border:1px solid rgba(0,194,106,.3)}
.dir-bear{background:rgba(240,67,88,.1);color:var(--red);border:1px solid rgba(240,67,88,.25)}
.dir-neutral{background:var(--surface2);color:var(--muted);border:1px solid var(--border)}
.htf-chip{font-family:var(--font-m);font-size:.7rem;color:var(--muted);
  padding:.2rem .65rem;border-radius:var(--r-full);border:1px solid var(--border);background:var(--surface2)}
.session-dot{width:7px;height:7px;border-radius:50%;display:inline-block;flex-shrink:0}
.map-label{font-size:.7rem;color:var(--muted);font-family:var(--font-m);background:var(--surface3);
  padding:.15rem .5rem;border-radius:var(--r-full);border:1px solid var(--border)}
/* Key levels */
.levels{padding:.75rem 1rem;border-top:1px solid var(--border);
  display:grid;grid-template-columns:1fr 1fr;gap:.4rem}
.level-item{font-size:.75rem}
.level-label{color:var(--muted);font-family:var(--font-m);font-size:.65rem}
.level-val{font-family:var(--font-m);font-weight:600;font-size:.78rem}
.level-eq{color:var(--orange)}
.level-sweep{color:var(--gold)}
.level-fvg-bull{color:var(--green)}
.level-fvg-bear{color:var(--red)}
/* Confluence */
.confluence{padding:.75rem 1rem;border-top:1px solid var(--border)}
.cf-title{font-family:var(--font-m);font-size:.65rem;letter-spacing:.08em;color:var(--muted);margin-bottom:.5rem}
.cf-list{display:flex;flex-direction:column;gap:.3rem;max-height:150px;overflow-y:auto}
.cf-item{display:flex;align-items:flex-start;gap:.4rem;font-size:.73rem;color:var(--muted)}
.cf-item.ok{color:var(--text)}
.cf-dot{width:6px;height:6px;border-radius:50%;flex-shrink:0;margin-top:.3rem}
.cf-ok{background:var(--green)}
.cf-no{background:var(--faint)}
/* Map-only overlay */
.map-overlay{background:rgba(0,0,0,.55);display:flex;align-items:center;
  justify-content:center;padding:.5rem 1rem;font-size:.75rem;color:var(--muted);
  font-family:var(--font-m);border-top:1px solid var(--border)}
/* Expand toggle */
.expand-btn{width:100%;padding:.5rem;font-size:.72rem;color:var(--muted);
  border-top:1px solid var(--border);background:var(--surface2);
  transition:color var(--ease);letter-spacing:.03em;font-family:var(--font-m)}
.expand-btn:hover{color:var(--text)}
/* Loading skeleton */
.skeleton{animation:shimmer 1.5s infinite linear;
  background:linear-gradient(90deg,var(--surface2) 25%,var(--surface3) 50%,var(--surface2) 75%);
  background-size:200% 100%;border-radius:var(--r);height:1rem}
@keyframes shimmer{0%{background-position:200% 0}100%{background-position:-200% 0}}
/* Error state */
.error-card{border-color:rgba(240,67,88,.3);background:rgba(240,67,88,.04)}
/* Toast */
.toast{position:fixed;bottom:1.5rem;right:1.5rem;background:var(--surface);
  border:1px solid var(--border);border-radius:var(--r2);padding:.75rem 1.25rem;
  font-size:.8rem;box-shadow:0 8px 32px rgba(0,0,0,.5);z-index:200;
  opacity:0;transform:translateY(8px);transition:all .25s;pointer-events:none}
.toast.show{opacity:1;transform:none}
/* Responsive */
@media(max-width:600px){.main{padding:1rem}.nav{padding:.75rem 1rem}.grid{grid-template-columns:1fr}}
/* Scrollbar */
::-webkit-scrollbar{width:6px;height:6px}
::-webkit-scrollbar-track{background:var(--bg)}
::-webkit-scrollbar-thumb{background:var(--border);border-radius:3px}
/* Trade Plan */
.trade-plan{border-top:1px solid var(--border);padding:.85rem 1rem}
.tp-bull{background:rgba(0,194,106,.04)}
.tp-bear{background:rgba(240,67,88,.04)}
.tp-header{display:flex;align-items:center;gap:.6rem;margin-bottom:.7rem;flex-wrap:wrap}
.tp-action{font-family:var(--font-d);font-size:1.05rem;font-weight:800;letter-spacing:.03em;
  padding:.25rem .85rem;border-radius:var(--r-full)}
.tp-buy{background:rgba(0,194,106,.2);color:var(--green);border:1.5px solid rgba(0,194,106,.5)}
.tp-sell{background:rgba(240,67,88,.18);color:var(--red);border:1.5px solid rgba(240,67,88,.45)}
.tp-header-label{font-family:var(--font-m);font-size:.62rem;letter-spacing:.08em;color:var(--muted)}
.tp-risk{font-family:var(--font-m);font-size:.7rem;color:var(--gold);margin-left:auto;
  background:var(--gold-glow);padding:.15rem .55rem;border-radius:var(--r-full);
  border:1px solid var(--gold-dim)}
.tp-conflict{font-size:.7rem;color:var(--orange);font-family:var(--font-m);
  background:rgba(245,158,11,.08);border:1px solid rgba(245,158,11,.25);
  border-radius:var(--r);padding:.3rem .6rem;margin-bottom:.6rem}
.tp-rows{display:flex;flex-direction:column;gap:.3rem}
.tp-row{display:flex;justify-content:space-between;align-items:center;
  padding:.35rem .6rem;border-radius:var(--r)}
.tp-row-entry{background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.07)}
.tp-row-sl{background:rgba(240,67,88,.08);border:1px solid rgba(240,67,88,.2)}
.tp-row-tp1{background:rgba(232,175,52,.08);border:1px solid rgba(232,175,52,.2)}
.tp-row-tp2{background:rgba(0,194,106,.08);border:1px solid rgba(0,194,106,.2)}
.tp-key{font-family:var(--font-m);font-size:.65rem;color:var(--muted);letter-spacing:.03em}
.tp-val{font-family:var(--font-m);font-weight:700;font-size:.82rem}
.tp-val-sl{color:var(--red)}
.tp-val-tp1{color:var(--gold)}
.tp-val-tp2{color:var(--green)}
.tp-val-entry{color:var(--text)}
</style>
</head>
<body>

<!-- NAV -->
<nav class="nav">
  <div class="nav-logo">
    <svg width="26" height="26" viewBox="0 0 26 26" fill="none">
      <rect x="1" y="13" width="4" height="10" rx="1" fill="#00c26a"/>
      <rect x="7" y="7" width="4" height="16" rx="1" fill="#00c26a" opacity=".65"/>
      <rect x="13" y="3" width="4" height="20" rx="1" fill="#00c26a"/>
      <rect x="19" y="9" width="4" height="14" rx="1" fill="#e8af34"/>
    </svg>
    <span>AMD <span class="accent">Kill Zone</span> Scanner</span>
  </div>
  <div class="clock">
    <strong id="clock">--:--:-- --</strong> AEST
  </div>
</nav>

<!-- SESSION BAR -->
<div class="session-bar">
  <button class="session-pill inactive" id="btn-all" onclick="filterSession('all')">ALL INSTRUMENTS</button>
  <button class="session-pill asian-active inactive" id="btn-asian" onclick="filterSession('asian')">ASIAN</button>
  <button class="session-pill london-active inactive" id="btn-london" onclick="filterSession('london')">LONDON KZ</button>
  <button class="session-pill active inactive" id="btn-ny" onclick="filterSession('ny')">NY KILL ZONE</button>
  <span class="next-session" id="next-session"></span>
  <button class="scan-btn" id="scan-btn" onclick="runScan()">
    <svg class="scan-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
    <svg class="spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><circle cx="12" cy="12" r="10" opacity=".25"/><path d="M12 2a10 10 0 0 1 10 10"/></svg>
    SCAN ALL
  </button>
</div>

<!-- MAIN -->
<main class="main">
  <!-- Summary -->
  <div class="summary" id="summary">
    <div class="summary-card"><span class="sc-label">ACTIVE SESSION</span><span class="sc-val" id="s-session" style="font-size:.85rem">—</span></div>
    <div class="summary-card"><span class="sc-label">SETUP READY</span><span class="sc-val green" id="s-ready">—</span></div>
    <div class="summary-card"><span class="sc-label">WATCH ENTRY</span><span class="sc-val gold" id="s-watch">—</span></div>
    <div class="summary-card"><span class="sc-label">ACCUMULATING</span><span class="sc-val blue" id="s-acc">—</span></div>
    <div class="summary-card"><span class="sc-label">LAST SCAN</span><span class="sc-val" id="s-time" style="font-size:.8rem;color:var(--muted)">Not scanned</span></div>
  </div>
  <!-- Grid -->
  <div class="grid" id="grid">
    <div style="grid-column:1/-1;text-align:center;padding:3rem;color:var(--muted);font-family:var(--font-m)">
      Press <strong style="color:var(--green)">SCAN ALL</strong> to start the scanner.
    </div>
  </div>
</main>

<div class="toast" id="toast"></div>

<script>
// ── Clock ──────────────────────────────────────────────────────────────────
function updateClock() {
  const now = new Date();
  const aest = new Date(now.toLocaleString('en-US', {timeZone: 'Australia/Sydney'}));
  const h = aest.getHours(), m = aest.getMinutes(), s = aest.getSeconds();
  const ampm = h >= 12 ? 'PM' : 'AM';
  const hh = String(h % 12 || 12).padStart(2,'0');
  document.getElementById('clock').textContent =
    `${hh}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')} ${ampm}`;
}
setInterval(updateClock, 1000);
updateClock();

// ── State ──────────────────────────────────────────────────────────────────
let currentFilter = 'all';
let lastData = null;

// ── Session filter ─────────────────────────────────────────────────────────
function filterSession(session) {
  currentFilter = session;
  ['all','asian','london','ny'].forEach(s => {
    const btn = document.getElementById('btn-'+s);
    if (btn) btn.classList.toggle('filter-active', s === session);
  });
  if (lastData) renderGrid(lastData);
}

// ── Scan ───────────────────────────────────────────────────────────────────
function runScan() {
  const btn = document.getElementById('scan-btn');
  btn.classList.add('loading');
  btn.disabled = true;
  showToast('Scanning 13 instruments…');

  fetch('/api/scan')
    .then(r => r.json())
    .then(data => {
      lastData = data;
      renderSession(data);
      renderGrid(data);
      renderSummary(data);
      btn.classList.remove('loading');
      btn.disabled = false;
      showToast('Scan complete ✓', 2000);
    })
    .catch(e => {
      console.error(e);
      btn.classList.remove('loading');
      btn.disabled = false;
      showToast('Scan failed — check console', 3000);
    });
}

// ── Render session pills ───────────────────────────────────────────────────
function renderSession(data) {
  const sessions = data.sessions;
  ['asian','london','ny'].forEach(s => {
    const btn = document.getElementById('btn-'+s);
    if (!btn) return;
    if (sessions.includes(s)) {
      btn.classList.remove('inactive');
    } else {
      btn.classList.add('inactive');
      btn.classList.remove('filter-active');
    }
  });
  document.getElementById('next-session').textContent = data.next_session || '';

  // Update summary session names
  const names = sessions.map(s => data.session_meta[s]?.name || s).join(' + ');
  document.getElementById('s-session').textContent = names || 'Between Sessions';
  document.getElementById('s-time').textContent = data.timestamp;
}

// ── Render summary counts ──────────────────────────────────────────────────
function renderSummary(data) {
  const inst = Object.values(data.instruments);
  document.getElementById('s-ready').textContent =
    inst.filter(i => i.phase === 'SETUP_READY').length;
  document.getElementById('s-watch').textContent =
    inst.filter(i => ['WATCH_ENTRY','SWEEP_DETECTED','SWEEP_IN_PROGRESS'].includes(i.phase)).length;
  document.getElementById('s-acc').textContent =
    inst.filter(i => i.phase === 'ACCUMULATING').length;
}

// ── Render grid ────────────────────────────────────────────────────────────
const TYPE_ICONS = {
  index: {icon:'📊', cls:'icon-index'},
  metal: {icon:'🥇', cls:'icon-metal'},
  forex: {icon:'💱', cls:'icon-forex'},
  crypto:{icon:'₿', cls:'icon-crypto'},
};
const SESSION_COLORS = {asian:'#3b82f6', london:'#e8af34', ny:'#00c26a', none:'#6b7a96'};

function phaseClass(phase) {
  return 'phase-' + (phase || 'no-data').toLowerCase().replace(/_/g,'-');
}
function barClass(r) {
  if (r >= 90) return 'bar-ready';
  if (r >= 70) return 'bar-watch';
  if (r >= 45) return 'bar-mid';
  if (r >= 10) return 'bar-low';
  return 'bar-0';
}
function gradeClass(g) {
  if (g === 'A+') return 'grade-aplus';
  if (g === 'A')  return 'grade-a';
  if (g === 'B')  return 'grade-b';
  return '';
}
function amdSegState(phase, seg) {
  // seg: 0=accum, 1=sweep, 2=distrib
  const map = {
    'ACCUMULATING': [1,0,0],
    'SWEEP_IN_PROGRESS': [1,1,0],
    'SWEEP_DETECTED': [1,1,0],
    'WATCH_ENTRY': [1,1,0],
    'SETUP_READY': [1,1,1],
  };
  const states = map[phase] || [0,0,0];
  if (!states[seg]) return '';
  if (seg === 0) return 'active-blue';
  if (seg === 1) return 'active-gold';
  return 'active-green';
}

function renderCard(inst, data) {
  const pm = data.phase_meta[inst.phase] || data.phase_meta['NO_DATA'];
  const ti = TYPE_ICONS[inst.type] || TYPE_ICONS.index;
  const sessions = data.sessions;
  const isCurrentSession = inst.sessions.some(s => sessions.includes(s));
  const isMapSession = (inst.map || []).some(s => sessions.includes(s));

  // Session dots
  const dots = inst.sessions.map(s =>
    `<span class="session-dot" style="background:${SESSION_COLORS[s]||'#6b7a96'}" title="${s}"></span>`
  ).join('');

  // Direction chip
  let dirChip = '';
  if (inst.direction === 'BULL') dirChip = '<span class="dir-chip dir-bull">↑ BULL</span>';
  else if (inst.direction === 'BEAR') dirChip = '<span class="dir-chip dir-bear">↓ BEAR</span>';
  else dirChip = '<span class="dir-chip dir-neutral">— NEUTRAL</span>';

  // HTF chip
  const htfColor = inst.htf_bias === 'BULLISH' ? 'var(--green)' :
                   inst.htf_bias === 'BEARISH' ? 'var(--red)' : 'var(--muted)';
  const htfChip = `<span class="htf-chip" style="color:${htfColor}">HTF ${inst.htf_bias}</span>`;

  // Map label
  const mapLabel = isMapSession && !isCurrentSession
    ? '<span class="map-label">📍 MAP ONLY</span>' : '';

  // Levels
  let levelsHtml = '';
  if (inst.range_high) {
    levelsHtml += `<div class="level-item"><div class="level-label">RANGE HIGH</div><div class="level-val">${inst.range_high}</div></div>`;
    levelsHtml += `<div class="level-item"><div class="level-label">RANGE LOW</div><div class="level-val">${inst.range_low}</div></div>`;
  }
  if (inst.range_atr_mult) {
    const tightLabel = inst.range_atr_mult < 1.5 ? '🟢 Very tight' : inst.range_atr_mult < 2.5 ? '🟡 Tight' : '🔴 Wide';
    levelsHtml += `<div class="level-item"><div class="level-label">RANGE / ATR</div><div class="level-val">${inst.range_atr_mult}x ${tightLabel}</div></div>`;
  }
  if (inst.sweep_price) {
    levelsHtml += `<div class="level-item"><div class="level-label">SWEEP LEVEL</div><div class="level-val level-sweep">${inst.sweep_price} ⚡</div></div>`;
  }
  if (inst.equal_highs && inst.equal_highs.length) {
    levelsHtml += `<div class="level-item"><div class="level-label">EQUAL HIGHS</div><div class="level-val level-eq">${inst.equal_highs[0]}</div></div>`;
  }
  if (inst.equal_lows && inst.equal_lows.length) {
    levelsHtml += `<div class="level-item"><div class="level-label">EQUAL LOWS</div><div class="level-val level-eq">${inst.equal_lows[0]}</div></div>`;
  }
  if (inst.fvgs && inst.fvgs.length) {
    const fvg = inst.fvgs[0];
    const fc = fvg.type === 'bull' ? 'level-fvg-bull' : 'level-fvg-bear';
    levelsHtml += `<div class="level-item"><div class="level-label">FVG (${fvg.type.toUpperCase()})</div><div class="level-val ${fc}">${fvg.low} – ${fvg.high}</div></div>`;
  }
  if (inst.order_blocks && inst.order_blocks.length) {
    const ob = inst.order_blocks[inst.order_blocks.length - 1];
    levelsHtml += `<div class="level-item"><div class="level-label">ORDER BLOCK (${ob.type.toUpperCase()})</div><div class="level-val">${ob.low} – ${ob.high}</div></div>`;
  }

  // Confluence items
  const cfItems = (inst.confluence_items || []).map(c =>
    `<div class="cf-item ${c.ok?'ok':''}">
      <span class="cf-dot ${c.ok?'cf-ok':'cf-no'}"></span>
      <span>${c.text}</span>
    </div>`
  ).join('');

  // Trade Plan HTML
  let tradePlanHtml = '';
  if (inst.trade_plan && ['WATCH_ENTRY','SETUP_READY'].includes(inst.phase)) {
    const tp = inst.trade_plan;
    const isBuy = tp.action === 'BUY';
    const conflictHtml = tp.htf_conflict
      ? `<div class="tp-conflict">⚠ HTF bias conflicts with direction — consider B-grade sizing only</div>` : '';
    tradePlanHtml = `
    <div class="trade-plan ${isBuy ? 'tp-bull' : 'tp-bear'}">
      <div class="tp-header">
        <span class="tp-action ${isBuy ? 'tp-buy' : 'tp-sell'}">${tp.action}</span>
        <span class="tp-header-label">LIMIT ORDER · SET & WAIT</span>
        <span class="tp-risk">${tp.risk_pct}% · $${tp.risk_usd.toLocaleString()}</span>
      </div>
      ${conflictHtml}
      <div class="tp-rows">
        <div class="tp-row tp-row-entry">
          <span class="tp-key">ENTRY ZONE (limit)</span>
          <span class="tp-val tp-val-entry">${tp.entry_low} – ${tp.entry_high}</span>
        </div>
        <div class="tp-row tp-row-sl">
          <span class="tp-key">STOP LOSS</span>
          <span class="tp-val tp-val-sl">✕  ${tp.sl}</span>
        </div>
        <div class="tp-row tp-row-tp1">
          <span class="tp-key">TP1 · 2:1R → close 50%</span>
          <span class="tp-val tp-val-tp1">${tp.tp1}</span>
        </div>
        <div class="tp-row tp-row-tp2">
          <span class="tp-key">TP2 · 3:1R → close 30%</span>
          <span class="tp-val tp-val-tp2">${tp.tp2}</span>
        </div>
      </div>
    </div>`;
  }

  // Card classes
  let cardClass = 'card';
  if (inst.phase === 'SETUP_READY') cardClass += ' setup-ready';
  else if (inst.phase === 'WATCH_ENTRY') cardClass += ' watch-entry';
  if (!isCurrentSession && !isMapSession) cardClass += ' card-inactive';

  const price = inst.price_fmt || (inst.current_price ? inst.current_price : '—');
  const readiness = inst.readiness || 0;

  // Map-only overlay note
  const mapOverlay = isMapSession && !isCurrentSession
    ? `<div class="map-overlay">📍 Map range only in current session — trade at London/NY open</div>`
    : '';

  // Error note
  const errorNote = inst.error
    ? `<div style="padding:.5rem 1rem;font-size:.72rem;color:var(--red);font-family:var(--font-m)">⚠ ${inst.note || inst.error}</div>`
    : '';

  return `
<div class="card ${cardClass}" id="card-${inst.key}" data-sessions="${inst.sessions.join(',')}">
  <div class="card-head">
    <div class="type-icon ${ti.cls}">${ti.icon}</div>
    <div class="card-title">
      <div class="card-name">${inst.name} ${dots}</div>
      <div class="card-label">${inst.label}</div>
    </div>
    <div class="card-price">${price}</div>
  </div>
  <!-- Phase badge -->
  <div style="padding:0 1rem .75rem;display:flex;align-items:center;gap:.5rem;flex-wrap:wrap">
    <span class="phase-badge ${phaseClass(inst.phase)}">${pm.icon} ${pm.label}</span>
    ${mapLabel}
  </div>
  <!-- AMD progress segments -->
  <div class="amd-bar-wrap">
    <div class="amd-phases">
      <div class="amd-seg ${amdSegState(inst.phase,0)}"></div>
      <div class="amd-seg ${amdSegState(inst.phase,0)}"></div>
      <div class="amd-seg ${amdSegState(inst.phase,0)}"></div>
      <div class="amd-seg ${amdSegState(inst.phase,1)}"></div>
      <div class="amd-seg ${amdSegState(inst.phase,1)}"></div>
      <div class="amd-seg ${amdSegState(inst.phase,2)}"></div>
    </div>
    <div class="amd-labels"><span>① Accum</span><span>② Sweep</span><span>③ Setup</span></div>
  </div>
  <!-- Readiness bar -->
  <div class="readiness-wrap">
    <div class="readiness-bar-outer">
      <div class="readiness-bar-inner ${barClass(readiness)}" style="width:${readiness}%"></div>
    </div>
    <span class="readiness-pct" style="color:${readiness>=90?'var(--green)':readiness>=70?'var(--gold)':readiness>=45?'var(--blue)':'var(--muted)'}">${readiness}%</span>
    <span class="grade-chip ${gradeClass(inst.grade)}">${inst.grade}</span>
  </div>
  <!-- Direction + HTF -->
  <div class="meta-row">
    ${dirChip} ${htfChip}
    ${inst.bos_detected ? '<span style="font-size:.7rem;color:var(--green);font-family:var(--font-m);font-weight:700">✓ BOS</span>' : ''}
    ${inst.sweep_detected ? '<span style="font-size:.7rem;color:var(--orange);font-family:var(--font-m)">⚡ Sweep</span>' : ''}
    ${inst.equal_highs?.length ? '<span style="font-size:.7rem;color:var(--orange);font-family:var(--font-m)">EQ Highs</span>' : ''}
    ${inst.equal_lows?.length ? '<span style="font-size:.7rem;color:var(--orange);font-family:var(--font-m)">EQ Lows</span>' : ''}
  </div>
  ${errorNote}
  ${mapOverlay}
  <!-- Key levels -->
  ${levelsHtml ? `<div class="levels">${levelsHtml}</div>` : ''}
  <!-- Trade Plan -->
  ${tradePlanHtml}
  <!-- Confluence -->
  ${cfItems ? `
  <div class="confluence">
    <div class="cf-title">CONFLUENCE CHECK</div>
    <div class="cf-list">${cfItems}</div>
  </div>` : ''}
</div>`;
}

function renderGrid(data) {
  const grid = document.getElementById('grid');

  // Sort: setup ready first, then watch, then accumulating, then others
  const order = {'SETUP_READY':0,'WATCH_ENTRY':1,'SWEEP_DETECTED':2,'SWEEP_IN_PROGRESS':3,'ACCUMULATING':4,'NO_STRUCTURE':5,'NO_DATA':6,'ERROR':7};
  const sorted = Object.values(data.instruments).sort((a,b) =>
    (order[a.phase]||5) - (order[b.phase]||5)
  );

  grid.innerHTML = sorted.map(inst => renderCard(inst, data)).join('');

  // Apply filter
  applyFilter();
}

function applyFilter() {
  if (currentFilter === 'all') {
    document.querySelectorAll('.card').forEach(c => c.classList.remove('hidden'));
    return;
  }
  document.querySelectorAll('.card').forEach(c => {
    const sessions = (c.dataset.sessions || '').split(',');
    c.classList.toggle('hidden', !sessions.includes(currentFilter));
  });
}

// ── Toast ──────────────────────────────────────────────────────────────────
let toastTimer;
function showToast(msg, dur=4000) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), dur);
}

// ── Auto filter to current session on load ─────────────────────────────────
(function() {
  const now = new Date();
  const aest = new Date(now.toLocaleString('en-US', {timeZone: 'Australia/Sydney'}));
  const h = aest.getHours() + aest.getMinutes() / 60;
  let session = 'all';
  if (h >= 9 && h < 18) session = 'asian';
  if (h >= 17 && h < 20) session = 'london';
  if (h >= 22.5 || h < 1) session = 'ny';
  filterSession(session);
  // Auto-scan on load
  setTimeout(() => runScan(), 300);
})();
</script>
</body>
</html>
"""

# ── Launch ────────────────────────────────────────────────────────────────────
def open_browser():
    time.sleep(1.2)
    webbrowser.open('http://localhost:5010')

if __name__ == '__main__':
    print("\n" + "─"*60)
    print("  AMD Kill Zone Scanner")
    print("─"*60)
    print("  Starting on http://localhost:5010")
    print("  Press Ctrl+C to stop")
    print("─"*60 + "\n")
    threading.Thread(target=open_browser, daemon=True).start()
    app.run(host='0.0.0.0', port=5010, debug=False, use_reloader=False)
