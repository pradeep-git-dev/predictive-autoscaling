// Real HTTP load in wall-clock stages. No trace or replay synchronization is needed.
import http from 'k6/http';

const rates = __ENV.RATES.split(',').map((rps) => Math.round(Number(rps) * 60));
const target = (__ENV.TARGET || 'http://demo-api').replace(/\/$/, '');

export const options = {
  discardResponseBodies: true,
  noConnectionReuse: true,
  scenarios: {
    live: {
      executor: 'ramping-arrival-rate',
      startRate: rates[0],
      timeUnit: '1m',
      preAllocatedVUs: 50,
      maxVUs: 500,
      stages: rates.map((rate) => ({ target: rate, duration: `${__ENV.STAGE_SECONDS}s` })),
    },
  },
};

export default function () {
  http.get(`${target}/work`, { timeout: '5s', tags: { name: 'work' } });
}

export function handleSummary(data) {
  const values = (name) => data.metrics[name]?.values;
  return {
    stdout: `PAS_SUMMARY ${JSON.stringify({
      requests: values('http_reqs')?.count ?? 0,
      error_rate: values('http_req_failed')?.rate,
      dropped_iterations: values('dropped_iterations')?.count ?? 0,
      p95_ms: values('http_req_duration')?.['p(95)'],
    })}\n`,
  };
}
