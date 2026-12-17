/**
 * Browser sign-in state for CheerApp (same login model as the other RefereeX apps - see
 * ../backend/app/auth.py): a persistent clientIdentifier per browser, a fresh
 * sessionIdentifier per login, and the access/refresh token pair. Stored in localStorage.
 */
const KEY = "cheerapp.auth";
const CLIENT_KEY = "cheerapp.clientIdentifier";

function uuid() {
  return crypto.randomUUID ? crypto.randomUUID() : "10000000-1000-4000-8000-100000000000".replace(/[018]/g, (c) =>
    (c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (c / 4)))).toString(16));
}

export class AuthSession {
  constructor() {
    this.clientIdentifier = localStorage.getItem(CLIENT_KEY);
    if (!this.clientIdentifier) {
      this.clientIdentifier = uuid();
      localStorage.setItem(CLIENT_KEY, this.clientIdentifier);
    }
    const saved = JSON.parse(localStorage.getItem(KEY) || "null");
    this.sessionIdentifier = saved?.sessionIdentifier ?? null;
    this.accessToken = saved?.accessToken ?? null;
    this.refreshToken = saved?.refreshToken ?? null;
    this.account = saved?.account ?? null;
  }

  get signedIn() {
    return Boolean(this.accessToken);
  }

  /** Start a new login attempt: a new session identifier (the client identifier stays). */
  beginLogin() {
    this.sessionIdentifier = uuid();
    return this.identifierHeaders();
  }

  identifierHeaders() {
    return { "X-Client-Identifier": this.clientIdentifier, "X-Session-Identifier": this.sessionIdentifier };
  }

  /** @param {{accessToken: string, refreshToken: string, account: object}} tokens */
  save(tokens) {
    this.accessToken = tokens.accessToken;
    this.refreshToken = tokens.refreshToken;
    this.account = tokens.account;
    localStorage.setItem(KEY, JSON.stringify({
      sessionIdentifier: this.sessionIdentifier,
      accessToken: this.accessToken,
      refreshToken: this.refreshToken,
      account: this.account,
    }));
  }

  clear() {
    this.accessToken = this.refreshToken = this.account = null;
    localStorage.removeItem(KEY);
  }
}
