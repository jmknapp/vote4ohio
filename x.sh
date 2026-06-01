time curl -sS -u 'indivisible:nokings' \
  'http://127.0.0.1:8765/api/field/nearby?lat=41.0814&lon=-81.5190&miles=1&party=D&limit=100' \
  -o /dev/null -w '%{time_total}s\n'
