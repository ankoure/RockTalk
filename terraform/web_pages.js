// CloudFront Function, viewer request, on the web app's behavior (web.tf).
// The app is one page: /explore, /account, /callback and any other path that
// isn't a file get index.html, and the app's router shows the page (or its
// "No such page"). Files keep their path. /api/* and /tiles/* have their own
// behaviors and never get here.
function handler(event) {
  var request = event.request;
  var last = request.uri.substring(request.uri.lastIndexOf('/') + 1);
  if (last.indexOf('.') === -1) {
    request.uri = '/index.html';
  }
  return request;
}
