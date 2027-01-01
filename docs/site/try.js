// The three pages on which the programs themselves run. What a program says is
// put on the page as text and never as HTML, since a post is a stranger's.
'use strict';
(() => {
  const at = (id) => document.getElementById(id);
  const form = at('try'), state = at('state'), out = at('answer');
  const button = form.querySelector('button[type=submit]');
  let hand, waiting = {}, early = [], count = 0, share = 0;
  let isReady = false;

  function make(tag, text, name) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (name) node.className = name;
    return node;
  }
  const list = (items, turn) => {
    const node = make('ul');
    for (const item of items) node.append(turn(item));
    return node;
  };

  // -- the program ----------------------------------------------------------
  function start() {
    if (hand) return;
    const where = new URL('worker.js', new URL('site/', document.baseURI));
    const link = URL.createObjectURL(new Blob([`import(${JSON.stringify(
      where.href)}).catch((fault) => postMessage({ failed: String(fault) }));`],
    { type: 'text/javascript' }));
    hand = new Worker(link, { type: 'module' });
    hand.onmessage = ({ data }) => {
      if (data.ready) {
        isReady = true;                 // before this nobody listens there
        for (const one of early) hand.postMessage(one);
        early = [];
        return;
      }
      if (data.share !== undefined) {
        share = data.share;
        if (state.className === 'busy') state.textContent = getting();
        return;
      }
      if (data.id === undefined) { broken(); return; }
      const go = waiting[data.id];
      delete waiting[data.id];
      if (go) go(data);
    };
    hand.onerror = broken;
  }
  const getting = () => 'Getting the program ready, about 6 MB the first ' +
    `time: ${share}%`;
  function broken() {
    share = 0;
    for (const go of Object.values(waiting)) go({ failed: 'not started' });
    waiting = {};
    early = [];
    isReady = false;
    if (hand) hand.terminate();
    hand = undefined;
  }
  function ask(what, asked, file) {
    start();
    return new Promise((go) => {
      waiting[++count] = go;
      const one = { id: count, what, asked, file };
      if (isReady) hand.postMessage(one); else early.push(one);
    });
  }
  // Only the answer's own headline goes along, and nothing of what was pasted.
  function tell(said) {
    const page = document.querySelector('h1').textContent;
    const words = said.headline || said.meaning;
    const box = make('div', undefined, 'tell');
    const link = make('a', 'Tell its maker, on GitHub');
    link.href = `${form.dataset.tell}?` + new URLSearchParams({
      template: 'was-this-right.yml', title: `Was this right? ${page}`,
      page: `${page} (${said.version})`, said: words });
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    const copy = copier('Copy a short report', () => `${page} (Atlas ` +
      `${said.version}) told me: "${words}" I think that is `);
    const row = make('p', undefined, 'row');
    row.append(link, copy);
    box.append(make('h3', 'Was this right?'), make('p', 'If not, one ' +
      'sentence from you makes it better. Only the headline above goes ' +
      'along, and nothing that you pasted.'), row, make('p', 'GitHub needs ' +
      'a free account. Without one, copy the report and answer where you ' +
      'found this page.', 'fine'));
    return box;
  }
  function copier(words, text) {
    const copy = make('button', words, 'copy');
    copy.type = 'button';
    copy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(text());
        copy.textContent = 'Copied';
      } catch { copy.textContent = 'Select it and copy'; }
    });
    return copy;
  }
  async function run(what, asked, file, show) {
    button.disabled = true;
    out.hidden = true;
    state.className = 'busy';
    state.textContent = isReady ? 'Reading' : getting();
    let data;
    try {
      data = await ask(what, asked, file);
    } catch (fault) {
      data = { failed: String(fault) };
    }
    button.disabled = false;
    state.className = '';
    if (data.failed) {
      state.textContent = 'The program could not start here. Look whether you ' +
        'are online and your browser is up to date, or install it as shown ' +
        'below.';
      return;
    }
    if (data.said.error) {
      state.textContent = data.said.error[0].toUpperCase() +
        data.said.error.slice(1) + '.';
      return;
    }
    state.textContent = '';
    out.replaceChildren(...show(data.said), tell(data.said));
    out.hidden = false;
    out.focus({ preventScroll: true });
    out.scrollIntoView({ block: 'start', behavior: matchMedia(
      '(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  }
  form.addEventListener('focusin', start, { once: true });
  form.addEventListener('pointerdown', start, { once: true });

  const stamp = (word, kind) => make('strong', word, `stamp ${kind}`);

  // -- is this job real? ------------------------------------------------------
  function job(said) {
    const [word, kind] = { stop: ['Stop', 'refused'],
      careful: ['Ask first', 'asked'] }[said.verdict] || ['No proof', 'asked'];
    const top = make('div', undefined, 'verdict');
    top.append(make('h2', said.meaning), stamp(word, kind));
    const parts = [top];
    const post = make('div', undefined, 'post');
    for (const [text, marked] of said.text) {
      post.append(marked ? make('b', text) : text);
    }
    for (const one of said.hidden) {
      const secret = make('p', one.text || '', 'secret');
      secret.append(make('small', `Hidden: ${one.how}`));
      post.append(secret);
    }
    const side = make('div', undefined, 'found');
    if (said.signs.length) {
      side.append(make('h3', 'What was found'), list(said.signs, (sign) => {
        const item = make('li', undefined, sign.stop ? 'stop' : '');
        item.append(make('b', sign.title), make('span', sign.why));
        return item;
      }));
    }
    if (said.asked.length) {
      side.append(make('h3', 'Do not miss, if you answer'),
        list(said.asked, (text) => make('li', text)));
    }
    if (said.missing.length && said.verdict !== 'stop') {
      side.append(make('h3', 'What it does not say'),
        list(said.missing, (text) => make('li', text)));
    }
    parts.push(post, side);
    if (said.letter && said.missing.length) {
      const letter = make('div', undefined, 'reply');
      const copy = copier('Copy it', () => said.letter);
      letter.append(make('h3', 'A message that asks for it'),
        make('pre', said.letter), copy);
      parts.push(letter);
    }
    return parts;
  }

  // -- was it luck? -----------------------------------------------------------
  const money = (n) => Math.round(n).toLocaleString('en');
  const part = (n) => `${(100 * n).toFixed(1)}%`;
  function often(chance) {
    if (chance >= 0.995) return 'practically all';
    return chance < 0.01 ? 'fewer than 1 in 100' :
      `${Math.round(100 * chance)} in 100`;
  }
  function luck(said) {
    const [word, kind] = { no: ['No', 'refused'],
      'maybe luck': ['Maybe luck', 'asked'],
      'good, but holding won': ['Not worth it', 'asked'],
      'more than luck': ['More than luck', 'passed'],
    }[said.verdict] || ['Too little', 'asked'];
    const top = make('div', undefined, 'verdict');
    top.append(make('h2', said.headline), stamp(word, kind));
    const drawn = new DOMParser().parseFromString(said.picture,
      'image/svg+xml').documentElement;
    const figure = make('figure', undefined, 'ticket');
    figure.append(document.importNode(drawn, true));
    const key = make('p', undefined, 'fine key');
    key.append(make('i', '', 'k1'), 'the idea ', make('i', '', 'k2'),
      'holding ', make('i', '', 'k3'),
      'nine of ten timings that know nothing');
    const table = make('table', undefined, 'ledger');
    for (const row of [
      ['', 'The idea', 'Holding'],
      [`${money(said.began_with)} became`, money(said.idea.became),
        money(said.holding.became)],
      ['A year', part(said.idea.a_year), part(said.holding.a_year)],
      ['Worst fall', part(said.idea.worst_fall),
        part(said.holding.worst_fall)],
      ['Time in the market', part(said.time_in_market), '100%'],
      ['Trades', said.trades, 1]]) {
      const line = table.insertRow();
      row.forEach((cell, n) => {
        const node = make((n && row[0]) || !cell ? 'td' : 'th', String(cell));
        if (node.tagName === 'TH') node.scope = row[0] ? 'row' : 'col';
        line.append(node);
      });
    }
    const chance = make('p', `As good by luck: ${often(said.chance_of_luck)}. ` +
      (said.ideas_tried > 1 ? `You have tried ${said.ideas_tried} ideas on ` +
        'these prices, and all of them count.' : 'This was your first idea ' +
        'on these prices. Each further one counts.'), 'chance');
    const notes = said.about_the_prices.map((text) => make('p',
      `Look at the prices: ${text}.`, 'note'));
    return [top, figure, key, table, chance, ...notes];
  }

  // -- what can my AI app do? -------------------------------------------------
  const ABLE = { yours: 'reads what is yours', others: 'reads what others wrote',
    out: 'can send out', changes: 'changes or deletes', runs: 'runs programs' };
  function app(said) {
    const [word, kind] = { leak: ['Too much', 'refused'],
      look: ['Not yet', 'refused'], unknown: ['Ask first', 'asked'],
    }[said.verdict] || ['No proof', 'asked'];
    const top = make('div', undefined, 'verdict');
    top.append(make('h2', said.headline), stamp(word, kind));
    const parts = [top], side = make('div', undefined, 'found');
    if (said.steps.length) {
      const way = make('ol', undefined, 'way');
      for (const step of said.steps) way.append(make('li', step));
      const how = make('div', undefined, 'post');
      how.append(make('h3', 'How it would go'), way);
      parts.push(how);
    }
    side.append(make('h3', 'What each one can do'),
      list(said.helpers, (one) => {
        const item = make('li');
        item.append(make('b', one.name), make('span', one.what ||
          'not known here'));
        const marks = make('p', undefined, 'able');
        for (const what of one.can) {
          marks.append(make('i', ABLE[what], said.verdict === 'leak' &&
            ['yours', 'others', 'out'].includes(what) ? 'leg' : ''), ' ');
        }
        if (one.can.length) item.append(marks);
        return item;
      }));
    if (said.advice.length) {
      side.append(make('h3', 'What to do'),
        list(said.advice, (text) => make('li', text)));
    }
    if (said.findings.length) {
      side.append(make('h3', 'Also worth a look'),
        list(said.findings, (one) => {
          const item = make('li', undefined, one.level === 'high' ? 'stop' : '');
          item.append(make('b', one.server), make('span', one.what));
          return item;
        }));
    }
    parts.push(side);
    return parts;
  }

  // -- the forms ----------------------------------------------------------------
  const chosen = (name) => form.elements[name].value;
  const file = at('file');
  const what = form.dataset.what;
  if (what !== 'luck') {
    const samples = JSON.parse(at('samples').textContent);
    for (const one of form.querySelectorAll('[data-sample]')) {
      one.addEventListener('click', () => {
        at('text').value = samples[one.dataset.sample];
        if (one.dataset.kind) form.elements.kind.value = one.dataset.kind;
        form.requestSubmit();
      });
    }
    file.addEventListener('change', () => { if (file.files[0]) send(); });
    const send = async () => {
      const one = file.files[0];
      const bytes = one && await one.arrayBuffer();
      run(what, { name: one ? one.name : '', text: at('text').value,
        code: what === 'app' && chosen('kind') === 'code' },
      bytes, what === 'app' ? app : job);
      file.value = '';
    };
    form.addEventListener('submit', (event) => { event.preventDefault();
      send(); });
  } else {
    for (const one of form.querySelectorAll('[data-hold]')) {
      one.addEventListener('click', () => {
        form.elements.way.value = 'hold';
        at('hold').value = one.dataset.hold;
      });
    }
    file.addEventListener('change', () => {
      if (file.files[0]) form.elements.prices.value = 'own';
    });
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const own = chosen('prices') === 'own', one = file.files[0];
      if (own && !one) {
        state.textContent = 'Choose your file of prices first.';
        file.focus();
        return;
      }
      const hold = chosen('way') === 'hold';
      const order = chosen('order');
      run('luck', { prices: chosen('prices'), name: one ? one.name : '',
        hold: hold ? at('hold').value : '', buy: hold ? '' : at('buy').value,
        sell: hold ? '' : at('sell').value, fee: at('fee').value,
        before: at('before').value,
        day_first: order === '' ? null : order === 'day',
      }, own ? await one.arrayBuffer() : undefined, luck);
    });
  }
  form.classList.add('ready');
})();
