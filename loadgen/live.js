// Real HTTP load in wall-clock stages. No trace or replay synchronization is needed.
import http from 'k6/http';
import exec from 'k6/execution';

const rates = __ENV.RATES.split(',').map((rps) => Math.round(Number(rps) * 60));
const target = (__ENV.TARGET || 'http://demo-api').replace(/\/$/, '');
const durations = __ENV.STAGE_DURATIONS?.split(',') || rates.map(() => __ENV.STAGE_SECONDS);
const targets = __ENV.STAGE_DURATIONS ? rates.slice(1) : rates;

export const options = {
  discardResponseBodies: true,
  noConnectionReuse: true,
  summaryTrendStats: ['p(95)', 'p(99)'],
  scenarios: {
    live: {
      executor: 'ramping-arrival-rate',
      startRate: rates[0],
      timeUnit: '1m',
      preAllocatedVUs: __ENV.STAGE_DURATIONS ? 600 : 50,
      maxVUs: __ENV.STAGE_DURATIONS ? 800 : 500,
      stages: targets.map((rate, i) => ({ target: rate, duration: `${durations[i]}s` })),
    },
  },
};

export default function () {
  if (exec.scenario.iterationInTest === 0) {
    console.log(`PAS_START ${exec.scenario.startTime / 1000}`);
  }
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
      p99_ms: values('http_req_duration')?.['p(99)'],
    })}\n`,
  };
}
