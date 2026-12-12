# ADR-0005: One error envelope

**Status:** Accepted

## Decision

Every error response from the API, from the BFF proxy, and from rate limiting has this shape:

```json
{ "error": { "error_code": "NOT_FOUND", "message": "…", "details": {}, "correlation_id": "…" } }
```

- **Field names:** `error_code` is a stable machine-readable string; `message` is safe to show to users; `details` is structured and never contains input values or internals; `correlation_id` links the response to logs.
- **Domain errors:** they subclass `PlatformError`, or are mapped once through `ErrorRegistry.register`, instead of one exception handler per error type. A `PlatformError` raised with `expose=False` renders its class's default message and empty `details`.
- **Catch-all handlers:** FastAPI's `RequestValidationError`, `HTTPException` and unhandled `Exception` are all mapped into the envelope. A 500 never includes the exception message.
- **Clients:** `@papita/web-core` `ApiError` parses the envelope. A legacy fallback also reads FastAPI's `{"detail": …}` shape.
