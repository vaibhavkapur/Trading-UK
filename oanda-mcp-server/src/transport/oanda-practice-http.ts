import { normalizeQuote } from '../domain/quote-cache.js';
import { assertPracticeUrl, type PracticeTokenAdapter } from '../domain/security.js';
import {
  DomainError,
  type AccountSnapshot,
  type Clock,
  type InstrumentSpec,
  type PositionRecord,
  type PriceQuote,
  type TransactionRecord,
} from '../domain/types.js';
import type {
  BrokerTransport,
  PracticeOrderRequest,
  PracticeOrderResponse,
  RawTransactionDelta,
} from './types.js';

export type FetchLike = (
  input: string | URL,
  init?: RequestInit,
) => Promise<{
  ok: boolean;
  status: number;
  statusText: string;
  json(): Promise<unknown>;
  text(): Promise<string>;
  body: ReadableStream<Uint8Array> | null;
}>;

interface OandaInstrumentDto {
  name: string;
  type: 'CURRENCY' | 'METAL' | 'CFD';
  displayName: string;
  pipLocation: number;
  displayPrecision: number;
  tradeUnitsPrecision: number;
  minimumTradeSize: string;
  maximumOrderUnits: string;
  marginRate: string;
}

interface OandaPriceDto {
  type?: string;
  instrument: string;
  time: string;
  tradeable: boolean;
  status: 'tradeable' | 'non-tradeable' | 'invalid';
  bids?: Array<{ price: string }>;
  asks?: Array<{ price: string }>;
  closeoutBid?: string;
  closeoutAsk?: string;
}

interface OandaAccountDto {
  account: {
    id: string;
    alias?: string;
    currency: string;
    balance: string;
    marginRate?: string;
    positions?: Array<{
      instrument: string;
      long?: { units: string; averagePrice?: string; tradeIDs?: string[] };
      short?: { units: string; averagePrice?: string; tradeIDs?: string[] };
    }>;
  };
  lastTransactionID: string;
}

/**
 * OANDA v20 Practice-only REST and NDJSON HTTP streaming transport.
 * Enforces practice-only HTTPS host allowlist on initialization and every request.
 */
export class OandaPracticeHttpTransport implements BrokerTransport {
  readonly mode = 'practice-http' as const;

  private readonly restBaseUrl: URL;
  private readonly streamBaseUrl: URL;
  private readonly accountId: string;
  private readonly tokenAdapter: PracticeTokenAdapter;
  private readonly quoteMaxAgeMs: number;
  private readonly clock: Clock;
  private readonly fetchFn: FetchLike;
  private cachedInstruments = new Map<string, InstrumentSpec>();

  constructor(options: {
    restBaseUrl: string;
    streamBaseUrl: string;
    accountId: string;
    tokenAdapter: PracticeTokenAdapter;
    quoteMaxAgeMs: number;
    clock?: Clock;
    fetchFn?: FetchLike;
  }) {
    this.restBaseUrl = assertPracticeUrl(options.restBaseUrl, 'rest');
    this.streamBaseUrl = assertPracticeUrl(options.streamBaseUrl, 'stream');
    this.accountId = options.accountId;
    this.tokenAdapter = options.tokenAdapter;
    this.quoteMaxAgeMs = options.quoteMaxAgeMs;
    this.clock = options.clock ?? (() => new Date());
    this.fetchFn = options.fetchFn ?? (globalThis.fetch as unknown as FetchLike);
  }

  private buildUrl(base: URL, path: string, kind: 'rest' | 'stream'): string {
    const url = new URL(path, base);
    assertPracticeUrl(url.toString(), kind);
    return url.toString();
  }

  private async requestJson<T>(
    path: string,
    init: RequestInit = {},
  ): Promise<T> {
    const url = this.buildUrl(this.restBaseUrl, path, 'rest');
    const authHeader = this.tokenAdapter.getAuthorizationHeader();

    let response;
    try {
      response = await this.fetchFn(url, {
        ...init,
        headers: {
          Authorization: authHeader,
          'Content-Type': 'application/json',
          Accept: 'application/json',
          ...(init.headers ?? {}),
        },
      });
    } catch (err) {
      const msg = this.tokenAdapter.redact(err instanceof Error ? err.message : String(err));
      throw new DomainError('TRANSPORT_ERROR', `OANDA practice REST request failed: ${msg}`, {
        path,
      });
    }

    if (!response.ok) {
      const bodyText = this.tokenAdapter.redact(await response.text().catch(() => ''));
      throw new DomainError(
        'TRANSPORT_ERROR',
        `OANDA practice REST HTTP ${response.status} ${response.statusText}: ${bodyText.slice(0, 240)}`,
        { status: response.status, path },
      );
    }

    return (await response.json()) as T;
  }

  async listInstruments(): Promise<InstrumentSpec[]> {
    const payload = await this.requestJson<{ instruments: OandaInstrumentDto[] }>(
      `/v3/accounts/${encodeURIComponent(this.accountId)}/instruments`,
    );

    const specs: InstrumentSpec[] = payload.instruments.map((inst) => {
      const [base = 'USD', quote = 'USD'] = inst.name.split('_');
      return {
        name: inst.name,
        type: inst.type,
        displayName: inst.displayName,
        baseCurrency: base,
        quoteCurrency: quote,
        pipLocation: inst.pipLocation,
        displayPrecision: inst.displayPrecision,
        tradeUnitsPrecision: inst.tradeUnitsPrecision,
        minimumTradeSize: inst.minimumTradeSize,
        maximumOrderUnits: inst.maximumOrderUnits,
        marginRate: inst.marginRate,
      };
    });

    this.cachedInstruments = new Map(specs.map((s) => [s.name, s]));
    return specs;
  }

  async getPrices(instruments?: readonly string[]): Promise<PriceQuote[]> {
    const list =
      instruments && instruments.length > 0
        ? instruments
        : [...this.cachedInstruments.keys()];

    if (list.length === 0) {
      return [];
    }

    const query = encodeURIComponent(list.join(','));
    const payload = await this.requestJson<{ prices: OandaPriceDto[] }>(
      `/v3/accounts/${encodeURIComponent(this.accountId)}/pricing?instruments=${query}`,
    );

    const now = this.clock();
    return payload.prices.map((p) => {
      const bid = p.bids?.[0]?.price ?? p.closeoutBid ?? '0';
      const ask = p.asks?.[0]?.price ?? p.closeoutAsk ?? '0';
      return normalizeQuote(
        {
          instrument: p.instrument,
          time: p.time,
          bid,
          ask,
          tradeable: p.tradeable,
          status: p.status,
          source: 'practice-rest',
        },
        this.cachedInstruments.get(p.instrument),
        now,
        this.quoteMaxAgeMs,
      );
    });
  }

  async *streamPrices(
    instruments: readonly string[],
    signal?: AbortSignal,
  ): AsyncGenerator<PriceQuote> {
    const query = encodeURIComponent(instruments.join(','));
    const url = this.buildUrl(
      this.streamBaseUrl,
      `/v3/accounts/${encodeURIComponent(this.accountId)}/pricing/stream?instruments=${query}`,
      'stream',
    );
    const authHeader = this.tokenAdapter.getAuthorizationHeader();

    const response = await this.fetchFn(url, {
      method: 'GET',
      headers: { Authorization: authHeader, Accept: 'application/octet-stream' },
      signal,
    });

    if (!response.ok || !response.body) {
      throw new DomainError(
        'TRANSPORT_ERROR',
        `OANDA practice pricing stream failed with HTTP ${response.status}`,
        { status: response.status },
      );
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buffer = '';

    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let nlIdx = buffer.indexOf('\n');
        while (nlIdx >= 0) {
          const line = buffer.slice(0, nlIdx).trim();
          buffer = buffer.slice(nlIdx + 1);
          if (line.length > 0) {
            const msg = JSON.parse(line) as OandaPriceDto;
            if (msg.type === 'PRICE' || msg.instrument) {
              const bid = msg.bids?.[0]?.price ?? msg.closeoutBid ?? '0';
              const ask = msg.asks?.[0]?.price ?? msg.closeoutAsk ?? '0';
              yield normalizeQuote(
                {
                  instrument: msg.instrument,
                  time: msg.time,
                  bid,
                  ask,
                  tradeable: msg.tradeable,
                  status: msg.status,
                  source: 'practice-stream',
                },
                this.cachedInstruments.get(msg.instrument),
                this.clock(),
                this.quoteMaxAgeMs,
              );
            }
          }
          nlIdx = buffer.indexOf('\n');
        }
      }
    } finally {
      reader.releaseLock();
    }
  }

  async getAccountSnapshot(): Promise<AccountSnapshot> {
    const payload = await this.requestJson<OandaAccountDto>(
      `/v3/accounts/${encodeURIComponent(this.accountId)}`,
    );

    const positions: PositionRecord[] = [];
    for (const pos of payload.account.positions ?? []) {
      const longUnits = Number(pos.long?.units ?? '0');
      const shortUnits = Number(pos.short?.units ?? '0');
      if (longUnits !== 0 && pos.long?.averagePrice) {
        positions.push({
          instrument: pos.instrument,
          units: pos.long.units,
          averagePrice: pos.long.averagePrice,
          openedAt: this.clock().toISOString(),
          tradeId: pos.long.tradeIDs?.[0] ?? 'unknown',
        });
      }
      if (shortUnits !== 0 && pos.short?.averagePrice) {
        positions.push({
          instrument: pos.instrument,
          units: pos.short.units,
          averagePrice: pos.short.averagePrice,
          openedAt: this.clock().toISOString(),
          tradeId: pos.short.tradeIDs?.[0] ?? 'unknown',
        });
      }
    }

    return {
      accountId: payload.account.id,
      alias: payload.account.alias ?? 'OANDA Practice Account',
      currency: payload.account.currency,
      balance: payload.account.balance,
      marginRate: payload.account.marginRate ?? '0.0333',
      lastTransactionID: payload.lastTransactionID,
      asOf: this.clock().toISOString(),
      positions,
    };
  }

  async getTransactionsSince(sinceTransactionID: string): Promise<RawTransactionDelta> {
    const payload = await this.requestJson<{
      transactions: Array<{
        id: string;
        time: string;
        type: string;
        instrument?: string;
        units?: string;
        price?: string;
        pl?: string;
        accountBalance?: string;
        reason?: string;
        clientExtensions?: { id?: string; comment?: string };
      }>;
      lastTransactionID: string;
    }>(
      `/v3/accounts/${encodeURIComponent(this.accountId)}/transactions/sinceid?id=${encodeURIComponent(sinceTransactionID)}`,
    );

    const transactions: TransactionRecord[] = (payload.transactions ?? []).map((tx) => ({
      id: tx.id,
      time: tx.time,
      type: tx.type,
      instrument: tx.instrument,
      units: tx.units,
      price: tx.price,
      pl: tx.pl,
      accountBalance: tx.accountBalance ?? '0.00',
      reason: tx.reason,
      clientOrderId: tx.clientExtensions?.id,
      comment: tx.clientExtensions?.comment,
    }));

    return {
      accountId: this.accountId,
      sinceTransactionID,
      lastTransactionID: payload.lastTransactionID,
      transactions,
    };
  }

  async getAllTransactions(): Promise<TransactionRecord[]> {
    const delta = await this.getTransactionsSince('0');
    return delta.transactions;
  }

  async submitPracticeOrder(request: PracticeOrderRequest): Promise<PracticeOrderResponse> {
    if (request.intent !== 'PRACTICE_DEMO') {
      throw new DomainError(
        'INVALID_INTENT',
        'OandaPracticeHttpTransport only accepts PRACTICE_DEMO order intents',
      );
    }

    const orderBody: Record<string, unknown> = {
      type: request.orderType,
      instrument: request.instrument,
      units: request.units,
      timeInForce: request.orderType === 'LIMIT' ? 'GTC' : 'FOK',
      positionFill: 'DEFAULT',
      clientExtensions: {
        id: request.clientOrderId,
        comment: `practice-mcp:${request.correlationId}`,
      },
    };

    if (request.limitPrice) {
      orderBody['price'] = request.limitPrice;
    }
    if (request.stopLossPrice) {
      orderBody['stopLossOnFill'] = { price: request.stopLossPrice };
    }
    if (request.takeProfitPrice) {
      orderBody['takeProfitOnFill'] = { price: request.takeProfitPrice };
    }

    const payload = await this.requestJson<{
      orderFillTransaction?: { id: string; price: string; units: string; time: string };
      orderCreateTransaction?: { id: string; price?: string; units: string; time: string };
    }>(`/v3/accounts/${encodeURIComponent(this.accountId)}/orders`, {
      method: 'POST',
      body: JSON.stringify({ order: orderBody }),
    });

    const fill = payload.orderFillTransaction ?? payload.orderCreateTransaction;
    if (!fill) {
      throw new DomainError(
        'TRANSPORT_ERROR',
        'OANDA practice order response did not include fill or create transaction',
      );
    }

    return {
      transactionId: fill.id,
      fillPrice: fill.price ?? request.limitPrice ?? '0',
      units: fill.units,
      time: fill.time,
    };
  }
}
