// Create or update the one arch-impact comment on a pull request, found by its marker.
const fs = require('fs');

const MARKER = '<!-- arch-impact -->';
const LIMIT = 65000; // GitHub rejects comments over 65,536 characters

module.exports = async ({ github, context, core, issue, bodyPath }) => {
  let body = fs.readFileSync(bodyPath, 'utf8');
  if (!body.startsWith(MARKER)) body = `${MARKER}\n${body}`;
  if (body.length > LIMIT) body = `${body.slice(0, LIMIT - 40)}\n\n…(truncated)\n`;
  const { owner, repo } = context.repo;
  const comments = await github.paginate(github.rest.issues.listComments, { owner, repo, issue_number: issue, per_page: 100 });
  // only a bot's own comment: a person quoting the marker must not be overwritten (a PAT user would post anew)
  const mine = comments.find((c) => c.user && c.user.type === 'Bot' && (c.body || '').startsWith(MARKER));
  if (mine) {
    await github.rest.issues.updateComment({ owner, repo, comment_id: mine.id, body });
    core.info(`Updated comment ${mine.html_url}`);
  } else {
    const { data } = await github.rest.issues.createComment({ owner, repo, issue_number: issue, body });
    core.info(`Created comment ${data.html_url}`);
  }
};
