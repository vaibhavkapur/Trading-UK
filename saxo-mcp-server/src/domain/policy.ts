import type { AccountPolicy, OperationName, SaxoMcpConfig } from '../config/schema.js';
import { Decimal } from '../domain/decimal.js';
import { CapabilityDeniedError, RiskLimitExceededError } from '../domain/errors.js';
import type { AssetType, OrderType } from '../domain/types.js';

export interface OrderPolicyCheckInput {
  accountKey: string;
  assetType: AssetType;
  orderType: OrderType;
  currency: string;
  amount: Decimal;
  notionalGbp: Decimal;
  currentOpenPositions: number;
  forSubmission: boolean;
}

/**
 * Enforces per-account and per-asset capability, permission, and risk limits.
 */
export class CapabilityPolicyEngine {
  private readonly config: SaxoMcpConfig;

  public constructor(config: SaxoMcpConfig) {
    this.config = config;
  }

  public getAccountPolicy(accountKey: string): AccountPolicy {
    const policy = this.config.accountPolicies[accountKey];
    if (!policy) {
      throw new CapabilityDeniedError(
        'ACCOUNT_NOT_PERMITTED',
        `Account "${accountKey}" is not registered in the SIM capability policy.`,
        { details: { accountKey } },
      );
    }
    if (!policy.enabled) {
      throw new CapabilityDeniedError(
        'ACCOUNT_DISABLED',
        `Account "${accountKey}" is disabled in the SIM capability policy.`,
        { details: { accountKey } },
      );
    }
    return policy;
  }

  public assertOperationPermitted(accountKey: string, operation: OperationName): AccountPolicy {
    const policy = this.getAccountPolicy(accountKey);
    if (!policy.allowedOperations.includes(operation)) {
      throw new CapabilityDeniedError(
        'OPERATION_NOT_PERMITTED',
        `Operation "${operation}" is not permitted for account "${accountKey}".`,
        {
          details: {
            accountKey,
            operation,
            allowedOperations: policy.allowedOperations,
          },
        },
      );
    }
    return policy;
  }

  public assertAssetPermitted(accountKey: string, assetType: AssetType): AccountPolicy {
    const policy = this.getAccountPolicy(accountKey);
    if (!policy.allowedAssetTypes.includes(assetType)) {
      throw new CapabilityDeniedError(
        'ASSET_TYPE_NOT_PERMITTED',
        `AssetType "${assetType}" is not permitted on account "${accountKey}". Allowed: ${policy.allowedAssetTypes.join(', ')}.`,
        {
          details: {
            accountKey,
            assetType,
            allowedAssetTypes: policy.allowedAssetTypes,
          },
        },
      );
    }
    return policy;
  }

  public assertOrderPermitted(input: OrderPolicyCheckInput): void {
    const operation: OperationName = input.forSubmission
      ? 'submit_approved_order'
      : 'propose_order';
    const policy = this.assertOperationPermitted(input.accountKey, operation);
    this.assertAssetPermitted(input.accountKey, input.assetType);

    const override = policy.perAssetOverrides?.[input.assetType];
    if (override?.allowDemoOrderSubmission === false) {
      throw new CapabilityDeniedError(
        'ASSET_EXECUTION_DISABLED',
        override.reason ??
          `Demo order workflow for AssetType "${input.assetType}" is disabled on account "${input.accountKey}".`,
        {
          details: {
            accountKey: input.accountKey,
            assetType: input.assetType,
          },
        },
      );
    }

    if (!policy.allowedOrderTypes.includes(input.orderType)) {
      throw new CapabilityDeniedError(
        'ORDER_TYPE_NOT_PERMITTED',
        `OrderType "${input.orderType}" is not permitted on account "${input.accountKey}". Allowed: ${policy.allowedOrderTypes.join(', ')}.`,
        {
          details: {
            accountKey: input.accountKey,
            orderType: input.orderType,
            allowedOrderTypes: policy.allowedOrderTypes,
          },
        },
      );
    }

    const currency = input.currency.toUpperCase();
    if (!policy.allowedCurrencies.includes(currency)) {
      throw new CapabilityDeniedError(
        'CURRENCY_NOT_PERMITTED',
        `Instrument currency "${currency}" is not permitted on account "${input.accountKey}".`,
        {
          details: {
            accountKey: input.accountKey,
            currency,
            allowedCurrencies: policy.allowedCurrencies,
          },
        },
      );
    }

    if (input.currentOpenPositions >= policy.maxOpenPositions) {
      throw new RiskLimitExceededError(
        'MAX_OPEN_POSITIONS_EXCEEDED',
        `Account "${input.accountKey}" already has ${input.currentOpenPositions} open positions (limit: ${policy.maxOpenPositions}).`,
        {
          details: {
            accountKey: input.accountKey,
            currentOpenPositions: input.currentOpenPositions,
            maxOpenPositions: policy.maxOpenPositions,
          },
        },
      );
    }

    const maxQtyRaw =
      override?.maxOrderQuantity ?? policy.maxOrderQuantityByAssetType[input.assetType];
    if (maxQtyRaw) {
      const maxQty = Decimal.parse(maxQtyRaw);
      if (input.amount.gt(maxQty)) {
        throw new RiskLimitExceededError(
          'MAX_QUANTITY_EXCEEDED',
          `Order quantity ${input.amount.toString()} exceeds max permitted ${maxQty.toString()} for ${input.assetType} on account "${input.accountKey}".`,
          {
            details: {
              accountKey: input.accountKey,
              assetType: input.assetType,
              amount: input.amount.toString(),
              maxQuantity: maxQty.toString(),
            },
          },
        );
      }
    }

    const maxNotionalRaw = override?.maxOrderNotionalGbp ?? policy.maxOrderNotionalGbp;
    const maxNotional = Decimal.parse(maxNotionalRaw);
    if (input.notionalGbp.gt(maxNotional)) {
      throw new RiskLimitExceededError(
        'MAX_NOTIONAL_EXCEEDED',
        `Estimated order notional GBP ${input.notionalGbp.toFixed(2)} exceeds account/asset limit GBP ${maxNotional.toFixed(2)}.`,
        {
          details: {
            accountKey: input.accountKey,
            assetType: input.assetType,
            estimatedNotionalGbp: input.notionalGbp.toFixed(2),
            maxOrderNotionalGbp: maxNotional.toFixed(2),
          },
        },
      );
    }
  }

  public describeAccountCapabilities(accountKey?: string): Record<string, AccountPolicy> {
    if (accountKey) {
      return { [accountKey]: this.getAccountPolicy(accountKey) };
    }
    return { ...this.config.accountPolicies };
  }
}
