/**
 * Timezone bookkeeping: first sign-in auto-detects; afterwards the stored
 * setting wins and a divergent browser zone only surfaces a suggestion in
 * #tz-suggest-banner.
 */
(function() {
  const readDismissed = function() {
    try {
      return localStorage.getItem('tz-suggest-dismissed');
    } catch (err) {
      return null;
    }
  };
  const stored = document.documentElement.getAttribute('data-timezone') || '';
  const detected = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  if (!detected) return;
  if (!stored) {
    // A failure needs no recovery path: the setting stays unset, so the next
    // page load tries again. It does need to be visible.
    window.saveUserSetting('core', 'timezone', detected).catch(function(err) {
      console.warn('Timezone save failed:', err);
    });
    return;
  }
  if (stored === detected) return;
  // Storage throws rather than returning null when the browser refuses it
  // (private windows, blocked site data). An unreadable dismissal is not a
  // dismissal, and letting it escape would kill the banner below with it.
  if (readDismissed() === detected) return;
  document.addEventListener('DOMContentLoaded', function() {
    const banner = document.getElementById('tz-suggest-banner');
    if (!banner) return;
    const zone = document.createElement('strong');
    zone.textContent = detected;
    const text = document.createElement('span');
    // The zone is an element, so the sentence is split around its placeholder
    // rather than interpolated: the translation decides where it goes.
    const [before, after = ''] = gettext('Your browser looks like it is in %(zone)s. Update your timezone?').split('%(zone)s');
    text.append(before, zone, after);
    let saving = false;
    const alert = document.createElement('inline-alert');
    alert.setAttribute('type', 'info');
    alert.setAttribute('icon', 'globe');
    const update = document.createElement('button');
    update.type = 'button';
    update.setAttribute('slot', 'actions');
    update.className = 'btn btn-xs btn-primary';
    update.textContent = gettext('Update');
    update.addEventListener('click', function() {
      if (saving) return;
      saving = true;
      window.saveUserSetting('core', 'timezone', detected).then(function() {
        window.location.reload();
      }).catch(function(err) {
        const failed = gettext('Could not save your timezone. Try again?');
        // A zone the server's database lacks is refused, and says so; a
        // request that got no answer has no response to read.
        const said = err.response ? window.apiErrorFrom(err.response, failed) : Promise.resolve(failed);
        return said.then(function(message) {
          saving = false;
          text.textContent = message;
        });
      });
    });
    const ignore = document.createElement('button');
    ignore.type = 'button';
    ignore.setAttribute('slot', 'actions');
    ignore.className = 'btn btn-xs btn-ghost';
    ignore.textContent = gettext('Ignore');
    ignore.addEventListener('click', function() {
      // Not while a save is in flight: its failure has to be able to reach the
      // user, and a dismissal stored here would outlive the banner.
      if (saving) return;
      try {
        localStorage.setItem('tz-suggest-dismissed', detected);
      } catch (err) {
        // Nothing to do: the prompt comes back next time, which beats losing
        // the dismissal of the banner in front of the user.
      }
      // Hide the wrapper instead of dismissing the inner alert, because removing only the alert would leave the opaque wrapper as an empty floating box.
      banner.classList.add('hidden');
    });
    alert.append(text, update, ignore);
    banner.appendChild(alert);
    banner.classList.remove('hidden');
  });
})();
