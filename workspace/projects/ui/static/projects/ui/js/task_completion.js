/**
 * Completing a task in one click, from a row, a card or the dashboard:
 * POST /api/v1/projects/tasks/{uuid}/complete moves it to its project's
 * first Done column, and the toast that says so offers to put it back.
 *
 *   taskCompletion.complete(uuid, { status, sprint }, { refresh })
 *
 * `status` and `sprint` are the task's own before the click, `sprint` ''
 * when it has none: entering a board column can pull a task into the
 * running sprint, so the undo restores both. `refresh` runs after each
 * request, failed ones included, to show the task as stored.
 *
 * Resolves to whether the task is done now. The server answers the task it
 * moved, and nothing (204) for one it found done: only the first is this
 * click's to undo.
 */
(function () {
  const TASK_API = '/api/v1/projects/tasks/';

  function headers() {
    return {
      'Content-Type': 'application/json',
      'X-CSRFToken': getCSRFToken(),
    };
  }

  async function send(url, init) {
    try {
      return await fetch(url, { ...init, headers: headers() });
    } catch (e) {
      return null;
    }
  }

  async function reopen(uuid, before, completed, refresh) {
    const patch = { status: before.status };
    const sprintNow = completed.sprint ? completed.sprint.uuid : '';
    if ((before.sprint || '') !== sprintNow) patch.sprint = before.sprint || null;
    const resp = await send(TASK_API + uuid, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    });
    if (!resp || !resp.ok) {
      AppAlert.error(
        await window.apiErrorFrom(resp, gettext('Could not reopen the task.'))
      );
    }
    if (refresh) refresh();
  }

  async function complete(uuid, before, { refresh } = {}) {
    const resp = await send(TASK_API + uuid + '/complete', { method: 'POST' });
    if (!resp || !resp.ok) {
      AppAlert.error(
        await window.apiErrorFrom(resp, gettext('Could not complete the task.'))
      );
      if (refresh) refresh();
      return false;
    }
    const task = resp.status === 204 ? null : await resp.json();
    if (refresh) refresh();
    if (!task) {
      AppAlert.info(gettext('This task was already done.'));
      return true;
    }
    AppAlert.success(
      interpolate(gettext('"%(title)s" is done.'), { title: task.title }, true),
      {
        actions: [
          {
            label: gettext('Undo'),
            onClick: () => reopen(uuid, before, task, refresh),
          },
        ],
      }
    );
    return true;
  }

  window.taskCompletion = { complete };

  // A task row of the dashboard's Today card (today_task.html): the card
  // reloads its rows once the task moved, so a done task leaves the list.
  window.todayTaskRow = function todayTaskRow() {
    return {
      completeTask(uuid, status, sprint) {
        return complete(
          uuid,
          { status, sprint },
          {
            refresh: () =>
              window.dispatchEvent(new CustomEvent('today-rows-changed')),
          }
        );
      },
    };
  };
})();
