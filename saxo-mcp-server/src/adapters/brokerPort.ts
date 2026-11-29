import type {
  Account,
  AssetType,
  BrokerOrderRecord,
  BrokerOrderRequest,
  Instrument,
  Quote,
  RawPosition,
} from '../domain/types.js';

export interface SearchInstrumentsParams {
  query?: string;
  assetTypes?: AssetType[];
  exchangeId?: string;
  limit?: number;
}

export interface SimCapabilitiesReport {
  adapter: 'offline-fixture' | 'sim-http';
  environment: 'SIM';
  liveEndpointsBlocked: true;
  endpoints: {
    instrumentSearch: 'SUPPORTED';
    accountBalances: 'SUPPORTED';
    positions: 'SUPPORTED';
    quotes: 'PARTIAL_SIM_ENTITLEMENT_DEPENDENT';
    demoOrderPlacement: 'SUPPORTED_WITH_HUMAN_APPROVAL';
    historicalPerformanceReporting: 'UNAVAILABLE_IN_SIM';
    taxStatementsAndCorporateActions: 'UNAVAILABLE_IN_SIM';
  };
  notes: string[];
}

/**
 * Transport-agnostic port separating domain logic from Saxo SIM HTTP and local fixtures.
 */
export interface SaxoBrokerPort {
  readonly adapterType: 'offline-fixture' | 'sim-http';

  searchInstruments(params: SearchInstrumentsParams): Promise<Instrument[]>;

  getInstrumentByIdentity(uic: number, assetType: AssetType): Promise<Instrument>;

  listAccounts(): Promise<Account[]>;

  getAccount(accountKey: string): Promise<Account>;

  getPositions(accountKey?: string): Promise<RawPosition[]>;

  getQuote(uic: number, assetType: AssetType, maxQuoteAgeSeconds: number): Promise<Quote>;

  placeDemoOrder(request: BrokerOrderRequest): Promise<BrokerOrderRecord>;

  findOrderByExternalReference(
    accountKey: string,
    externalReference: string,
  ): Promise<BrokerOrderRecord | null>;

  getSimCapabilities(): SimCapabilitiesReport;
}
