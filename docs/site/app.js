// The page works without this. It adds the copy buttons and the odds.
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
  document.querySelector('.live').hidden = false;
  show();
})();
