"""The page that a phone opens. It is one page, with one script, and works in
browsers of 2019, since the phones are old."""

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Orchestra</title>
<link rel="stylesheet" href="page.css">
<script src="page.js" defer></script>
</head>
<body>
<main id="door">
<h1>Come in and play</h1>
<p>This phone will help the laptop with its work, in this page. Nothing is
installed, and it stops when you close the page.</p>
<form id="enter">
<label for="name">What is it called?</label>
<input id="name" maxlength="24" autocomplete="off" placeholder="Kitchen">
<button>Join</button>
</form>
<p id="wrong" role="alert"></p>
</main>
<main id="stage" hidden>
<p id="called"></p>
<p id="count" aria-hidden="true">0</p>
<p id="now" role="status">Waiting for work</p>
<label class="tick"><input type="checkbox" id="charger" checked>
It is on a charger</label>
<label id="full" hidden>How full is its battery, in percent?
<input type="number" id="battery" min="0" max="100" inputmode="numeric"></label>
<section id="conduct" hidden>
<h2>Say what to do</h2>
<p>Tap the field, then the microphone on your keyboard, and speak.</p>
<form id="order">
<label for="text">Your sentence</label>
<textarea id="text" rows="3" maxlength="500"></textarea>
<button>Send</button>
</form>
<div id="answer" role="status"></div>
</section>
<p class="fine">Keep this page open and the screen on. If it goes dark, set the
screen to stay on longer in the phone's settings.</p>
<button id="leave" type="button">Leave</button>
</main>
</body>
</html>
"""

STYLE = """
:root{--night:#17130f;--brass:#f3b33d;--cream:#fff6e4;--soft:#cdbf9f}
*{box-sizing:border-box}
body{margin:0;background:var(--night);color:var(--cream);
font:19px/1.5 system-ui,sans-serif}
main{max-width:30em;margin:auto;padding:28px 22px 60px}
[hidden]{display:none!important}
h1{font-size:46px;line-height:1;margin:18px 0 20px;letter-spacing:-.02em}
h2{font-size:27px;line-height:1.1;margin:0 0 6px}
p{margin:0 0 16px}
label{display:block;margin:0 0 6px}
input:not([type=checkbox]),textarea{width:100%;font:inherit;padding:14px;
border:0;border-radius:4px;background:var(--cream);color:var(--night)}
button{font:700 20px/1 system-ui,sans-serif;width:100%;min-height:60px;
margin-top:12px;border:0;border-radius:4px;background:var(--brass);
color:var(--night)}
#leave{background:none;color:var(--soft);border:2px solid #5a4c36}
:focus-visible{outline:3px solid #fff;outline-offset:3px}
#called{color:var(--soft);margin:0}
#count{font:800 150px/1 system-ui,sans-serif;color:var(--brass);margin:0;
letter-spacing:-.05em}
#now{font-size:23px;min-height:2.6em}
#wrong:not(:empty){background:#7d1f1a;padding:12px;margin-top:16px}
.tick{display:flex;gap:12px;align-items:center;margin:20px 0 28px}
#full{margin:-14px 0 28px}
.tick input{width:30px;height:30px;accent-color:var(--brass)}
#conduct{border-top:3px solid var(--brass);padding:20px 0;margin-top:10px}
#answer:not(:empty){background:#2b241b;padding:14px;margin-top:14px;
white-space:pre-line}
.fine{font-size:16px;color:var(--soft)}
"""

SCRIPT = """'use strict';
(function () {
  var at = function (id) { return document.getElementById(id); };
  var key = '', done = 0, open = false, programs = {}, secret;
  secret = location.hash.slice(1);

  function send(path, body, about) {
    var given = { method: body === undefined ? 'GET' : 'POST',
      headers: { 'X-Key': key }, cache: 'no-store' };
    if (body !== undefined) {
      given.body = body instanceof Blob ? body : JSON.stringify(body);
      if (about) given.headers['X-About'] = JSON.stringify(about);
    }
    return fetch(path, given).then(function (answer) {
      if (answer.ok) return answer;
      return answer.json().then(function (said) {
        var fault = new Error(said.error); fault.status = answer.status;
        throw fault;
      });
    });
  }
  function rest(time) {
    return new Promise(function (go) { setTimeout(go, time); });
  }
  function tell(text) { at('now').textContent = text; }

  // -- photos ---------------------------------------------------------------
  function shrink(blob, about) {
    return createImageBitmap(blob).then(function (all) {
      var wide = all.width, high = all.height;
      var part = Math.min(1, about.longest / Math.max(wide, high));
      var w = Math.max(1, Math.round(wide * part));
      var h = Math.max(1, Math.round(high * part));
      var canvas = document.createElement('canvas');
      canvas.width = w; canvas.height = h;
      var brush = canvas.getContext('2d');
      brush.imageSmoothingQuality = 'high';
      if (about.type === 'image/jpeg') {      // which knows no transparency
        brush.fillStyle = '#fff'; brush.fillRect(0, 0, w, h);
      }
      brush.drawImage(all, 0, 0, w, h);
      if (all.close) all.close();
      return new Promise(function (go, fail) {
        canvas.toBlob(function (made) {
          canvas.width = canvas.height = 1;   // give the memory back
          if (!made || made.type !== about.type) {
            fail(new Error('this browser cannot write ' + about.type));
          } else go({ data: made, about: { wide: wide, high: high } });
        }, about.type, about.quality);
      });
    });
  }

  // -- a function of the owner's --------------------------------------------
  function program() {
    return send('program').then(function (a) { return a.json(); })
      .then(function (said) {
        if (programs[said.program]) return programs[said.program];
        var text = said.program + '\\n;onmessage = function (e) {' +
          'Promise.all(e.data.map(function (line) { return work(line); }))' +
          '.then(function (r) { postMessage({ r: r.map(function (v) {' +
          'return typeof v === "string" ? v : JSON.stringify(v); }) }); })' +
          '.catch(function (f) { postMessage({ f: String(f) }); }); };';
        programs = {};
        programs[said.program] = URL.createObjectURL(
          new Blob([text], { type: 'text/javascript' }));
        return programs[said.program];
      });
  }
  function run(blob, about) {
    return Promise.all([new Response(blob).json(), program()])
      .then(function (both) {
        return new Promise(function (go, fail) {
          var hand = new Worker(both[1]);
          var end = setTimeout(function () {
            hand.terminate();
            fail(new Error('no answer after ' + about.seconds + ' seconds'));
          }, about.seconds * 1000);
          hand.onmessage = function (e) {
            clearTimeout(end); hand.terminate();
            if (e.data.f) fail(new Error(e.data.f));
            else go({ data: new Blob([JSON.stringify(e.data.r)]), about: {} });
          };
          hand.onerror = function (e) {
            clearTimeout(end); hand.terminate();
            fail(new Error(e.message || 'the program is wrong'));
          };
          hand.postMessage(both[0]);
        });
      });
  }
  var skills = { photos: shrink, run: run };
  function able() {                           // an iPhone writes no WebP
    var can = [], small = document.createElement('canvas');
    small.width = small.height = 1;
    if (window.createImageBitmap && small.toBlob) {
      ['jpeg', 'webp'].forEach(function (type) {
        if (small.toDataURL('image/' + type).indexOf(type) > 0) {
          can.push('photos/' + type);
        }
      });
    }
    if (window.Worker) can.push('run');
    return can;
  }

  // -- how fast it is, before it is asked for anything ------------------------
  function trial() {
    var canvas = document.createElement('canvas');
    canvas.width = 1600; canvas.height = 1200;
    var brush = canvas.getContext('2d');
    for (var n = 0; n < 900; n++) {
      brush.fillStyle = 'hsl(' + n * 47 % 360 + ',60%,' + n % 90 + '%)';
      brush.fillRect(n * 97 % 1600, n * 61 % 1200, 90, 70);
    }
    var began = performance.now();
    return new Promise(function (go) {
      canvas.toBlob(function (blob) {
        if (!blob) { go({}); return; }
        shrink(blob, { longest: 1200, type: 'image/jpeg', quality: .8 })
          .then(function () {
            go({ photos: (performance.now() - began) / 1000 / 1.92 });
          }, function () { go({}); });
      }, 'image/jpeg', .8);
    }).catch(function () { return {}; });
  }

  // -- the work -------------------------------------------------------------
  function speak(text) {
    if (!window.speechSynthesis) return;
    speechSynthesis.speak(new SpeechSynthesisUtterance(text));
  }
  function one(task) {
    if (task.say) { tell(task.say); speak(task.say); return; }
    if (!task.piece) {
      tell('Waiting for work');
      return;
    }
    tell('Playing: ' + (task.kind === 'photos' ? 'a photo' : 'numbers'));
    return send('piece/' + task.piece).then(function (a) { return a.blob(); })
      .then(function (blob) { return skills[task.kind](blob, task.about); })
      .then(function (made) {
        return send('piece/' + task.piece, made.data, made.about)
          .then(function () {
            at('count').textContent = ++done; tell('Waiting for work');
          });
      }, function (fault) {
        if (fault.status) throw fault;        // the hall's word, not a fault
        return send('piece/' + task.piece, new Blob([]),
          { error: String(fault.message || fault).slice(0, 150)
            .replace(/[^\\x20-\\x7e]/g, '?') });
      });
  }
  function play() {
    if (!open) return;
    send('work').then(function (a) { return a.json(); }).then(one)
      .catch(function (fault) {
        if (fault.status === 403 && /not known/.test(fault.message)) {
          return enter().catch(function (no) {  // it was started again
            if (!no.status) return rest(3000);
            open = false;
            at('stage').hidden = true; at('door').hidden = false;
            at('wrong').textContent = no.message;
          });
        }
        if (fault.status) return;
        tell('The laptop does not answer. Trying again');
        return rest(3000);
      }).then(play);
  }
  function state() {
    if (!open) return;
    var said = { charger: at('charger').checked };
    var full = at('battery').value;           // over plain HTTP a browser
    at('full').hidden = said.charger || !!navigator.getBattery;  // is silent
    if (full !== '') said.battery = Math.min(100, Math.max(0, +full)) / 100;
    var ask = navigator.getBattery ? navigator.getBattery() :
      Promise.resolve(null);
    ask.then(function (b) {
      if (b) { said.battery = b.level; said.charger = b.charging; }
      return send('state', said);
    }).catch(function () {});
  }
  function awake() {
    if (navigator.wakeLock && document.visibilityState === 'visible') {
      navigator.wakeLock.request('screen').catch(function () {});
    }
  }
  function enter() {
    return trial().then(function (pace) {
      return send('join', { secret: secret, name: at('name').value,
        pace: pace, can: able() });
    }).then(function (a) { return a.json(); }).then(function (said) {
      key = said.key;
      at('door').hidden = true; at('stage').hidden = false;
      at('called').textContent = said.name + ' has done';
      at('conduct').hidden = !said.owner;
      tell('Waiting for work');
      try { localStorage.setItem('name', said.name); } catch (e) { /**/ }
      state(); awake();
    });
  }
  try { at('name').value = localStorage.getItem('name') || ''; }
  catch (e) { /* a private window has none */ }
  at('enter').addEventListener('submit', function (e) {
    e.preventDefault();
    var button = e.target.querySelector('button');
    button.disabled = true; at('wrong').textContent = '';
    if (window.speechSynthesis) {             // speaking has to begin in a tap
      speechSynthesis.speak(new SpeechSynthesisUtterance(' '));
    }
    enter().then(function () { open = true; play(); }, function (fault) {
      at('wrong').textContent = fault.message;
    }).then(function () { button.disabled = false; });
  });
  at('order').addEventListener('submit', function (e) {
    e.preventDefault();
    send('order', { text: at('text').value })
      .then(function (a) { return a.json(); })
      .then(function (said) {
        at('answer').textContent = said.answer; at('text').value = '';
        speak(said.answer);
      }, function (fault) { at('answer').textContent = fault.message; });
  });
  at('charger').addEventListener('change', state);
  at('battery').addEventListener('change', state);
  setInterval(state, 60000);
  document.addEventListener('visibilitychange', awake);
  at('leave').addEventListener('click', function () {
    open = false;
    send('leave', {}).catch(function () {}).then(function () {
      at('stage').hidden = true; at('door').hidden = false;
    });
  });
})();
"""
