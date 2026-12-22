# API rate limits

## Limits per plan

The REST API allows 60 requests per minute on Plus and 600 requests per minute on Team. The Free plan has no API access.

## When you hit the limit

A request over the limit gets HTTP status 429 with a Retry-After header giving the seconds to wait. Clients should back off and retry after that many seconds rather than retrying immediately.
