/**
 * Every error the client throws is a RavelError, except a TypeError for a wrong argument and the reason of an
 * AbortSignal the caller aborted. None of them carries the checked text.
 */
export class RavelError extends Error {
  /** A stable code to branch on: the server's error code ("unauthorized", "text_too_large", "overloaded", ...),
   * or "client_timeout", "connection_failed", "bad_response". */
  readonly code: string;
  /** The HTTP status, when the server answered. */
  readonly status: number | undefined;
  /** The server's request id, when there is one: its log line for this call has the same id. */
  readonly requestId: string | undefined;

  constructor(
    message: string,
    options: { code: string; status?: number | undefined; requestId?: string | undefined; cause?: unknown },
  ) {
    super(message, options.cause === undefined ? undefined : { cause: options.cause });
    this.name = new.target.name;
    this.code = options.code;
    this.status = options.status;
    this.requestId = options.requestId;
  }
}

/** The server answered with an error (4xx or 5xx). */
export class RavelApiError extends RavelError {
  /** For a 422 invalid_request: each field that is not valid and what is wrong with it. */
  readonly details: ReadonlyArray<{ field: string; message: string }> | undefined;

  constructor(
    message: string,
    options: {
      code: string;
      status?: number | undefined;
      requestId?: string | undefined;
      details?: ReadonlyArray<{ field: string; message: string }> | undefined;
    },
  ) {
    super(message, options);
    this.details = options.details;
  }
}

/** 401: no API key, or the wrong one. */
export class RavelAuthError extends RavelApiError {}

/** 503 or 504: the server is starting, overloaded or stopping, or a check took too long. Worth one retry after `retryAfterSeconds`. */
export class RavelUnavailableError extends RavelApiError {
  /** From the Retry-After header, when the server sent one. */
  readonly retryAfterSeconds: number | undefined;

  constructor(
    message: string,
    options: { code: string; status: number; requestId?: string | undefined; retryAfterSeconds?: number | undefined },
  ) {
    super(message, options);
    this.retryAfterSeconds = options.retryAfterSeconds;
  }
}

/** No answer within `timeoutMs`. */
export class RavelTimeoutError extends RavelError {}

/** The server could not be reached: refused, reset, DNS. The underlying error is `cause`. */
export class RavelConnectionError extends RavelError {}

/** The server answered 2xx with something that is not a Ravel answer, e.g. a proxy's page. */
export class RavelResponseError extends RavelError {}
