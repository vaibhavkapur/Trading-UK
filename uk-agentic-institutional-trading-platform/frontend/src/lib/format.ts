/**
 * The one shared number / money / time formatter for the terminal.
 *
 * Decimals arrive from the API as STRINGS. They are never passed through a JS
 * float here: rounding and grouping are done on the digits with BigInt, so what
 * is on screen is the API value rounded half away from zero, nothing else.
 * Floats the API itself sends as JSON numbers (ratios, Greeks) are formatted
 * with `toFixed`, which is the only precision they ever had.
 */

export type Numeric = string | number;
export type Maybe<T> = T | null | undefined;

export const DASH = '—';

interface Dec {
  neg: boolean;
  /** unscaled digits; value = digits / 10^scale */
  digits: bigint;
  scale: number;
}

const DECIMAL_RE = /^([+-])?(\d*)(?:\.(\d*))?(?:[eE]([+-]?\d+))?$/;

export function isDecimalString(value: unknown): value is string {
  return typeof value === 'string' && /^[+-]?(\d+\.?\d*|\.\d+)$/.test(value.trim());
}

export function parseDecimal(input: Maybe<Numeric>): Dec | null {
  if (input == null) return null;
  let text: string;
  if (typeof input === 'number') {
    if (!Number.isFinite(input)) return null;
    text = String(input);
  } else {
    text = input.trim();
  }
  const m = DECIMAL_RE.exec(text);
  if (!m) return null;
  const intPart = m[2] ?? '';
  const fracPart = m[3] ?? '';
  if (intPart === '' && fracPart === '') return null;
  let digits = BigInt((intPart + fracPart) || '0');
  let scale = fracPart.length;
  const exp = m[4] ? parseInt(m[4], 10) : 0;
  if (exp > 0) {
    if (exp >= scale) {
      digits *= 10n ** BigInt(exp - scale);
      scale = 0;
    } else {
      scale -= exp;
    }
  } else if (exp < 0) {
    scale += -exp;
  }
  return { neg: m[1] === '-' && digits !== 0n, digits, scale };
}

function rescale(d: Dec, dp: number): Dec {
  if (d.scale === dp) return d;
  if (d.scale < dp) return { ...d, digits: d.digits * 10n ** BigInt(dp - d.scale), scale: dp };
  const factor = 10n ** BigInt(d.scale - dp);
  const quotient = d.digits / factor;
  const remainder = d.digits % factor;
  const rounded = remainder * 2n >= factor ? quotient + 1n : quotient; // half away from zero
  return { neg: d.neg && rounded !== 0n, digits: rounded, scale: dp };
}

function group(intDigits: string): string {
  return intDigits.replace(/\B(?=(\d{3})+(?!\d))/g, ',');
}

function render(d: Dec, opts: { signed?: boolean; grouping?: boolean }): string {
  const raw = d.digits.toString().padStart(d.scale + 1, '0');
  const intDigits = raw.slice(0, raw.length - d.scale);
  const frac = d.scale > 0 ? raw.slice(raw.length - d.scale) : '';
  const body = (opts.grouping === false ? intDigits : group(intDigits)) + (frac ? `.${frac}` : '');
  if (d.neg) return `-${body}`;
  if (opts.signed && d.digits !== 0n) return `+${body}`;
  return body;
}

export interface FixedOptions {
  /** show an explicit + on positive values (P&L) */
  signed?: boolean;
  grouping?: boolean;
}

/** Fixed decimals, thousands separators. `—` when the value is missing or not numeric. */
export function formatFixed(value: Maybe<Numeric>, dp = 2, opts: FixedOptions = {}): string {
  const d = parseDecimal(value);
  if (!d) return DASH;
  return render(rescale(d, dp), opts);
}

/** Keep the API's own precision, clamped to [minDp, maxDp]; trailing zeros beyond minDp are dropped. */
export function formatAuto(value: Maybe<Numeric>, minDp = 0, maxDp = 6, opts: FixedOptions = {}): string {
  const d = parseDecimal(value);
  if (!d) return DASH;
  let r = rescale(d, Math.min(Math.max(d.scale, minDp), maxDp));
  while (r.scale > minDp && r.digits % 10n === 0n) r = { ...r, digits: r.digits / 10n, scale: r.scale - 1 };
  return render(r, opts);
}

/** Whole or fractional quantities (shares, lots, nominal). */
export function formatQuantity(value: Maybe<Numeric>): string {
  return formatAuto(value, 0, 6);
}

/** Money in an ISO currency: `GBP 1,234.50`. The currency code is always shown. */
export function formatMoney(value: Maybe<Numeric>, currency: Maybe<string>, dp = 2, opts: FixedOptions = {}): string {
  const text = formatFixed(value, dp, opts);
  if (text === DASH) return DASH;
  return currency ? `${currency} ${text}` : text;
}

/** Signed P&L: `GBP +57,656.00` / `GBP -1,573,885.42`. */
export function formatSignedMoney(value: Maybe<Numeric>, currency: Maybe<string>, dp = 2): string {
  return formatMoney(value, currency, dp, { signed: true });
}

/**
 * A quoted price with its quote unit after the number: `10,412.00 GBX`, `1.2650 USD`.
 * GBX is pence; GBX-quoted instruments settle in GBP, so the unit is never omitted.
 */
export function formatPrice(value: Maybe<Numeric>, unit: Maybe<string>, minDp = 2, maxDp = 6): string {
  const text = formatAuto(value, minDp, maxDp);
  if (text === DASH) return DASH;
  return unit ? `${text} ${unit}` : text;
}

/** A percentage that is already in percent units (15.83 -> `15.83%`). */
export function formatPercentValue(value: Maybe<Numeric>, dp = 2, opts: FixedOptions = {}): string {
  const text = formatFixed(value, dp, opts);
  return text === DASH ? DASH : `${text}%`;
}

/** A fraction of one (0.1583 -> `15.83%`). */
export function formatPercentFraction(value: Maybe<Numeric>, dp = 2, opts: FixedOptions = {}): string {
  const d = parseDecimal(value);
  if (!d) return DASH;
  const scaled: Dec = d.scale >= 2 ? { ...d, scale: d.scale - 2 } : { ...d, digits: d.digits * 10n ** BigInt(2 - d.scale), scale: 0 };
  return `${render(rescale(scaled, dp), opts)}%`;
}

export function formatBps(value: Maybe<Numeric>, dp = 2, opts: FixedOptions = {}): string {
  const text = formatFixed(value, dp, opts);
  return text === DASH ? DASH : `${text} bps`;
}

/** Plain ratio / model float (Greeks, Sharpe, leverage). */
export function formatNumber(value: Maybe<Numeric>, dp = 4, opts: FixedOptions = {}): string {
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return DASH;
    return formatFixed(value.toFixed(Math.min(dp + 2, 20)), dp, opts);
  }
  return formatFixed(value, dp, opts);
}

export function formatInteger(value: Maybe<Numeric>): string {
  return formatFixed(value, 0);
}

export function formatSeconds(value: Maybe<Numeric>, dp = 1): string {
  const text = formatFixed(value, dp);
  return text === DASH ? DASH : `${text} s`;
}

/** -1 / 0 / +1 from the digits (no float), for tone classes and aria text. */
export function signOf(value: Maybe<Numeric>): -1 | 0 | 1 {
  const d = parseDecimal(value);
  if (!d || d.digits === 0n) return 0;
  return d.neg ? -1 : 1;
}

/** Exact decimal sum of API strings (used only for clearly labelled UI subtotals). */
export function sumDecimals(values: ReadonlyArray<Maybe<Numeric>>): string {
  let scale = 0;
  const parsed: Dec[] = [];
  for (const v of values) {
    const d = parseDecimal(v);
    if (d) {
      parsed.push(d);
      scale = Math.max(scale, d.scale);
    }
  }
  let total = 0n;
  for (const d of parsed) {
    const scaled = d.digits * 10n ** BigInt(scale - d.scale);
    total += d.neg ? -scaled : scaled;
  }
  const neg = total < 0n;
  return render({ neg, digits: neg ? -total : total, scale }, { grouping: false });
}

/** Float view of a decimal string, for GEOMETRY ONLY (bar lengths). Never print the result. */
export function toFloat(value: Maybe<Numeric>): number {
  if (typeof value === 'number') return Number.isFinite(value) ? value : 0;
  const d = parseDecimal(value);
  if (!d) return 0;
  const n = Number(d.digits) / 10 ** d.scale;
  return d.neg ? -n : n;
}

// ---------------------------------------------------------------- time

const LONDON = 'Europe/London';

function parts(date: Date, options: Intl.DateTimeFormatOptions): Record<string, string> {
  const out: Record<string, string> = {};
  for (const p of new Intl.DateTimeFormat('en-GB', { timeZone: LONDON, hourCycle: 'h23', ...options }).formatToParts(date)) {
    out[p.type] = p.value;
  }
  return out;
}

export function parseInstant(value: Maybe<string>): Date | null {
  if (!value) return null;
  // Python may emit six fractional digits; trim to milliseconds for every JS engine.
  const normalised = value.replace(/(\.\d{3})\d+/, '$1');
  const date = new Date(normalised);
  return Number.isNaN(date.getTime()) ? null : date;
}

function zoneLabel(p: Record<string, string>): string {
  const name = p.timeZoneName ?? '';
  if (name === 'GMT' || name === 'BST') return name;
  if (/^(GMT|UTC)\+0?1(:00)?$/.test(name)) return 'BST';
  return 'GMT';
}

export interface TimeOptions {
  seconds?: boolean;
  millis?: boolean;
}

/** `30 Nov 2026 09:30:04 GMT` — always London wall time with an explicit GMT/BST label. */
export function formatLondon(value: Maybe<string>, opts: TimeOptions = { seconds: true }): string {
  const date = parseInstant(value);
  if (!date) return value ? String(value) : DASH;
  const p = parts(date, {
    day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'short',
  });
  let time = `${p.hour}:${p.minute}`;
  if (opts.seconds !== false || opts.millis) time += `:${p.second}`;
  if (opts.millis) time += `.${String(date.getUTCMilliseconds()).padStart(3, '0')}`;
  return `${p.day} ${p.month} ${p.year} ${time} ${zoneLabel(p)}`;
}

/** `09:30:04.002 GMT` — for intraday sequences where the date is given once elsewhere. */
export function formatLondonTime(value: Maybe<string>, opts: TimeOptions = { seconds: true }): string {
  const date = parseInstant(value);
  if (!date) return value ? String(value) : DASH;
  const p = parts(date, { hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'short' });
  let time = `${p.hour}:${p.minute}`;
  if (opts.seconds !== false || opts.millis) time += `:${p.second}`;
  if (opts.millis) time += `.${String(date.getUTCMilliseconds()).padStart(3, '0')}`;
  return `${time} ${zoneLabel(p)}`;
}

/** A calendar date with no time component (`2026-06-15` -> `15 Jun 2026`); no zone conversion. */
export function formatDate(value: Maybe<string>): string {
  if (!value) return DASH;
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!m) return formatLondon(value);
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  return `${m[3]} ${months[Number(m[2]) - 1] ?? m[2]} ${m[1]}`;
}

// ---------------------------------------------------------------- labels

const UNIT_SUFFIX: Array<[RegExp, string]> = [
  [/_gbp$/, 'GBP'], [/_usd$/, 'USD'], [/_eur$/, 'EUR'], [/_bps$/, 'bps'], [/_bp$/, 'bp'],
  [/_base$/, 'base ccy'], [/_pct$/, '%'], [/_pct_nav$/, 'fraction of NAV'], [/_us$/, 'µs'], [/_seconds$/, 's'],
  [/_days$/, 'days'], [/_settlement$/, 'settlement ccy'],
];

const ACRONYMS = new Set(['nav', 'var', 'es', 'fx', 'dv01', 'id', 'ids', 'isin', 'tca', 'oos', 'pnl', 'gbp', 'usd', 'eur', 'gbx', 'utc', 'adv', 'ytm', 'cagr', 'hhi', 'bsm', 'sdrt', 'ptm', 'mic', 'dsl', 'adf', 'fd', 'ex', 'sha256', 'url', 'fca', 'ibkr']);

/** `market_value_base` -> `Market value (base ccy)`. Used for generically rendered API objects. */
export function humanizeKey(key: string): string {
  let unit = '';
  let stem = key;
  for (const [re, label] of UNIT_SUFFIX) {
    if (re.test(key)) {
      unit = label;
      stem = key.replace(re, '');
      break;
    }
  }
  const words = stem.split(/[_\s]+/).filter(Boolean).map((w, i) => {
    if (ACRONYMS.has(w.toLowerCase())) return w.toLowerCase() === 'pnl' ? 'P&L' : w.toUpperCase();
    return i === 0 ? w.charAt(0).toUpperCase() + w.slice(1) : w;
  });
  const text = words.join(' ') || key;
  return unit ? `${text} (${unit})` : text;
}

/** `PARTIALLY_FILLED` -> `Partially filled`. */
export function humanizeStatus(status: Maybe<string>): string {
  if (!status) return DASH;
  const text = status.replace(/[_-]+/g, ' ').toLowerCase();
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function shortHash(hash: Maybe<string>, keep = 10): string {
  if (!hash) return DASH;
  return hash.length > keep * 2 ? `${hash.slice(0, keep)}…${hash.slice(-6)}` : hash;
}
