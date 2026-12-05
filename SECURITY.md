# Security

Report vulnerabilities privately on GitHub: open the repository's Security tab and click Report a vulnerability.
Please don't open a public issue.

Secretarybird runs on a single Mac and sends nothing over the network after the one-time model download. The
reports that matter most are:

- a way to read or change the encrypted history without its encryption key
- dictated text reaching a log or another app
- the model download accepting a file that doesn't match its pinned hash
- anything that lets another process use the app's Accessibility, Input Monitoring or Microphone permissions

Only the latest release gets fixes.
