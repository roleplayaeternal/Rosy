// Short-lived, retryable grants for verified document views only.
// Forms and submission results continue using the original one-time flow.
const PORTAL_GRANT_SECONDS_ = 300;

function portalTicketValid_(ticket) {
  return typeof ticket === 'string' && /^[a-f0-9]{64}$/.test(ticket);
}

function portalDocumentGrant_(cache, ticket) {
  const key = 'pg' + ticket;
  const existing = cache.get(key);
  if (existing) {
    const saved = JSON.parse(existing);
    if (saved.expires > Date.now()) return saved.job;
    cache.remove(key);
  }

  const raw = cache.get('r' + ticket);
  if (!raw) return null;
  const job = JSON.parse(raw);

  if (job.denied || job.unavailable || job.answers ||
      !['policy', 'handbook'].includes(job.route) ||
      typeof job.uid !== 'string' || !/^\d{15,20}$/.test(job.uid)) {
    return null;
  }

  // Only the signed worker can create an approved r-ticket.
  // Reserve its approval before the separate document retrieval RPC.
  cache.put(key, JSON.stringify({
    job: {uid: job.uid, username: job.username || '', route: job.route},
    expires: Date.now() + PORTAL_GRANT_SECONDS_ * 1000
  }), PORTAL_GRANT_SECONDS_);
  cache.remove('r' + ticket);
  return {uid: job.uid, username: job.username || '', route: job.route};
}

function portalStatus(ticket) {
  if (!portalTicketValid_(ticket)) return 'invalid';
  try {
    return locked_(cache => {
      if (portalDocumentGrant_(cache, ticket)) return 'ready';
      if (cache.get('r' + ticket)) return 'ready';
      return cache.get('j' + ticket) ? 'pending' : 'expired';
    });
  } catch (_) {
    console.warn('Rosehaven: verification status lookup failed');
    return 'unavailable';
  }
}

function portalRead(ticket, clientInfo) {
  if (!portalTicketValid_(ticket)) {
    return JSON.stringify({unavailable: true});
  }

  try {
    const job = locked_(cache => portalDocumentGrant_(cache, ticket));
    let result;

    if (job) {
      const p = config_();
      // Preserve the original audit's ticket-based deduplication.
      const security = auditAccess_(job, p, clientInfo, ticket);
      console.info('Rosehaven: verified document loading');
      result = {document: privateDocument_(job.route, p)};
      if (security) result.security = security;
    } else {
      // Forms, denials and submissions remain one-time results.
      result = readResult(ticket, clientInfo);
    }

    const output = JSON.stringify(result || {unavailable: true});
    console.info('Rosehaven: resource response prepared; bytes=' +
      Utilities.newBlob(output).getBytes().length + '; outcome=' +
      (result && result.document ? 'document' :
       result && result.sections ? 'form' :
       result && result.deny ? 'denied' :
       result && result.saved ? 'saved' :
       result && result.wait ? 'pending' : 'unavailable'));
    return output;
  } catch (_) {
    console.warn('Rosehaven: resource retrieval failed');
    return JSON.stringify({unavailable: true});
  }
}
