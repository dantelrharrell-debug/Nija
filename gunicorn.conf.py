"""Default Gunicorn access logging: never include query strings or referrers."""

# Do not use the full request line, request URL, query, or referrer: course
# claim links carry one-time credentials. Keep status, method, path and timing.
access_log_format = '%(m)s %(U)s %(H)s %(s)s %(B)s %(D)s'
