// The page works without this. It adds the copy buttons, the odds and the
// calls.
'use strict';
(() => {
  for (const button of document.querySelectorAll('.copy')) {
    if (!navigator.clipboard) break;
    button.hidden = false;
    button.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(button.dataset.copy);
        button.textContent = 'Copied';
      } catch {
        button.textContent = 'Press Ctrl+C';
      }
      setTimeout(() => { button.textContent = 'Copy'; }, 1800);
    });
  }

  const source = document.getElementById('data');
  if (!source) return;
  const data = JSON.parse(source.textContent);
  const at = (id) => document.getElementById(id);
  const when = at('when'), bars = at('bars'), share = at('share');
  const count = data.plans[0].days.length;
  when.max = count - 1;
  when.value = data.promised;
  const most = Math.max(...data.plans.flatMap((p) => p.days));
  for (let n = 0; n < count; n++) bars.append(document.createElement('i'));

  const first = new Date(data.first + 'T12:00:00Z');
  const day = (n) => new Date(first.getTime() + n * 864e5)
    .toLocaleDateString('en-GB', { day: 'numeric', month: 'long',
      year: 'numeric', timeZone: 'UTC' });
  // as critpath says it: what did not happen in the runs still could
  const odds = (part) => part < .01 ? 'under 1%'
    : part > .99 ? 'over 99%' : Math.round(part * 100) + '%';

  let plan = data.plans[0];
  const show = () => {
    const until = Number(when.value);
    let met = 0;
    plan.days.forEach((runs, n) => {
      if (n <= until) met += runs;
      bars.children[n].style.height = 100 * runs / most + '%';
      bars.children[n].classList.toggle('in', n <= until);
    });
    const said = odds(met / data.runs);
    share.textContent = said.replace(/^\D+/, (w) => w === 'under ' ? '<' : '>');
    share.setAttribute('aria-label', said);
    share.classList.toggle('none', met / data.runs < .01);
    at('day').textContent = day(until);
    when.setAttribute('aria-valuetext', day(until) + ', ' + said);
    at('blame').textContent = 'What costs the most time: ' + plan.blame
      .map(([task, days]) => `${task} (+${days} days)`).join(', ') + '.';
  };
  when.addEventListener('input', show);
  document.querySelectorAll('input[name=plan]').forEach((one) => {
    one.checked = one.value === '0';
    one.addEventListener('change', () => {
      plan = data.plans[Number(one.value)];
      show();
    });
  });
  show();

  // when wellcheck asks and calls, by the limits that it gave itself
  const { limits, plain, answer } = data.quiet, last = at('last');
  const clock = (minutes) => [minutes / 60 % 24, minutes % 60]
    .map((n) => String(Math.floor(n)).padStart(2, '0')).join(':')
    + (minutes >= 1440 ? ' the next day' : '');
  const line = (minutes, words) => {
    const item = document.createElement('li');
    const time = document.createElement('b');
    time.textContent = clock(minutes);
    item.append(time, words);
    return item;
  };
  const wait = () => {
    const began = last.value * 5;
    let now = began;
    while (now - began <= limits[Math.floor(now / 5) % limits.length]) now += 5;
    at('moved').textContent = clock(began);
    last.setAttribute('aria-valuetext', `${clock(began)}, asked at `
      + clock(now));
    at('calls').replaceChildren(
      line(now, 'Ada is asked if she is all right'),
      line(now + answer, 'Mina\u2019s phone rings'),
      line(now + 2 * answer, 'Sam\u2019s phone rings, and then it begins again'));
    at('plain').textContent = 'With one limit for the whole day, Mina would '
      + `hear at ${clock(began + plain + answer)}.`;
  };
  last.addEventListener('input', wait);
  wait();
  document.querySelectorAll('.live').forEach((e) => { e.hidden = false; });
})();
