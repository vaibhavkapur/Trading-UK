import crypto from 'node:crypto';
import util from 'node:util';
import { Redactor } from './redactor.js';

export type SecretName = 'T212_DEMO_API_KEY' | 'T212_APPROVAL_SIGNING_SECRET';

export interface SecretStoreOptions {
  readonly env?: NodeJS.ProcessEnv;
  readonly overrides?: Partial<Record<SecretName, string>>;
  readonly generateEphemeralApprovalSecret?: boolean;
  readonly redactor?: Redactor;
}

/**
 * Process-scoped secret store that keeps API keys and HMAC approval signing keys
 * strictly outside prompts, MCP tool responses, configuration files, and logs.
 */
export class SecretStore {
  private readonly secrets = new Map<SecretName, string>();
  private readonly redactor: Redactor;

  public constructor(options: SecretStoreOptions = {}) {
    const env = options.env ?? process.env;
    this.redactor = options.redactor ?? new Redactor();

    const apiKey = options.overrides?.T212_DEMO_API_KEY ?? env.T212_DEMO_API_KEY;
    if (apiKey && apiKey.trim().length > 0) {
      this.setSecret('T212_DEMO_API_KEY', apiKey.trim());
    }

    const approvalSecret =
      options.overrides?.T212_APPROVAL_SIGNING_SECRET ?? env.T212_APPROVAL_SIGNING_SECRET;
    if (approvalSecret && approvalSecret.trim().length > 0) {
      this.setSecret('T212_APPROVAL_SIGNING_SECRET', approvalSecret.trim());
    } else if (options.generateEphemeralApprovalSecret !== false) {
      this.setSecret('T212_APPROVAL_SIGNING_SECRET', crypto.randomBytes(32).toString('hex'));
    }
  }

  public getRedactor(): Redactor {
    return this.redactor;
  }

  public has(name: SecretName): boolean {
    return this.secrets.has(name);
  }

  public get(name: SecretName): string | undefined {
    return this.secrets.get(name);
  }

  public require(name: SecretName): string {
    const value = this.secrets.get(name);
    if (!value) {
      throw new Error(`Required secret "${name}" is not configured in the SecretStore.`);
    }
    return value;
  }

  public listConfiguredNames(): readonly SecretName[] {
    return Array.from(this.secrets.keys());
  }

  public toString(): string {
    return '[REDACTED SecretStore]';
  }

  public toJSON(): string {
    return '[REDACTED SecretStore]';
  }

  public [util.inspect.custom](): string {
    return `[REDACTED SecretStore keys=${JSON.stringify(this.listConfiguredNames())}]`;
  }

  private setSecret(name: SecretName, value: string): void {
    this.secrets.set(name, value);
    this.redactor.registerSecret(value);
  }
}
