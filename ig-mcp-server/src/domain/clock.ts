export interface Clock {
  nowMs(): number;
  nowIso(): string;
}

export class SystemClock implements Clock {
  public nowMs(): number {
    return Date.now();
  }

  public nowIso(): string {
    return new Date(this.nowMs()).toISOString();
  }
}

export class FixedClock implements Clock {
  private currentMs: number;

  public constructor(isoOrMs: string | number) {
    this.currentMs = typeof isoOrMs === 'number' ? isoOrMs : Date.parse(isoOrMs);
    if (Number.isNaN(this.currentMs)) {
      throw new RangeError(`Invalid FixedClock initial timestamp: ${String(isoOrMs)}`);
    }
  }

  public nowMs(): number {
    return this.currentMs;
  }

  public nowIso(): string {
    return new Date(this.currentMs).toISOString();
  }

  public advanceMs(deltaMs: number): void {
    this.currentMs += deltaMs;
  }

  public setMs(ms: number): void {
    this.currentMs = ms;
  }
}
