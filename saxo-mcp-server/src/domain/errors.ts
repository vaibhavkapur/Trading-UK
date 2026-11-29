export class SaxoMcpError extends Error {
  public readonly code: string;
  public readonly retryable: boolean;
  public readonly details?: Record<string, unknown>;

  public constructor(
    code: string,
    message: string,
    options?: { retryable?: boolean; details?: Record<string, unknown> },
  ) {
    super(message);
    this.name = new.target.name;
    this.code = code;
    this.retryable = options?.retryable ?? false;
    this.details = options?.details;
  }

  public toStructured(): Record<string, unknown> {
    return {
      error: this.name,
      code: this.code,
      message: this.message,
      retryable: this.retryable,
      ...(this.details ? { details: this.details } : {}),
    };
  }
}

export class InstrumentIdentityError extends SaxoMcpError {}
export class LiveEndpointBlockedError extends SaxoMcpError {}
export class CapabilityDeniedError extends SaxoMcpError {}
export class RiskLimitExceededError extends SaxoMcpError {}
export class StaleMarketDataError extends SaxoMcpError {}
export class ProposalError extends SaxoMcpError {}
export class ApprovalError extends SaxoMcpError {}
export class ReconciliationRequiredError extends SaxoMcpError {}
export class AuthError extends SaxoMcpError {}
export class ConfigurationError extends SaxoMcpError {}
