import type {
  AccountSnapshot,
  InstrumentSpec,
  PracticeOrderIntent,
  PriceQuote,
  ProposalOrderType,
  TransactionRecord,
} from '../domain/types.js';

export interface PracticeOrderRequest {
  clientOrderId: string;
  instrument: string;
  units: string;
  orderType: ProposalOrderType;
  limitPrice?: string;
  stopLossPrice?: string;
  takeProfitPrice?: string;
  intent: PracticeOrderIntent;
  correlationId: string;
}

export interface PracticeOrderResponse {
  transactionId: string;
  fillPrice: string;
  units: string;
  time: string;
}

export interface RawTransactionDelta {
  accountId: string;
  sinceTransactionID: string;
  lastTransactionID: string;
  transactions: TransactionRecord[];
}

export interface BrokerTransport {
  readonly mode: 'fixture' | 'practice-http';
  listInstruments(): Promise<InstrumentSpec[]>;
  getPrices(instruments?: readonly string[]): Promise<PriceQuote[]>;
  getAccountSnapshot(): Promise<AccountSnapshot>;
  getTransactionsSince(sinceTransactionID: string): Promise<RawTransactionDelta>;
  getAllTransactions(): Promise<TransactionRecord[]>;
  submitPracticeOrder(request: PracticeOrderRequest): Promise<PracticeOrderResponse>;
}
