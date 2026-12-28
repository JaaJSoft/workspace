// The name to show for a user, as the API and the stream describe one.
window.userDisplayName = function userDisplayName(user) {
  return `${user.first_name || ''} ${user.last_name || ''}`.trim() || user.username;
};
