// Keep verification polling separate from private document/form retrieval.
// Tickets are random, short-lived bearer capabilities from the existing gate.
function portalStatus(ticket) {
  if (typeof ticket !== 'string' || !/^[a-f0-9]{64}$/.test(ticket)) return 'invalid';
  try {
    return locked_(cache => {
      const raw = cache.get('r' + ticket);
      if (raw) return 'ready';
      return cache.get('j' + ticket) ? 'pending' : 'expired';
    });
  } catch (_) {
    return 'unavailable';
  }
}

function portalRead(ticket, clientInfo) {
  if (typeof ticket !== 'string' || !/^[a-f0-9]{64}$/.test(ticket)) {
    return JSON.stringify({unavailable:true});
  }
  console.info('Rosehaven: loading verified resource');
  try {
    const result = readResult(ticket, clientInfo);
    const output = JSON.stringify(result || {unavailable:true});
    console.info('Rosehaven: resource response prepared; bytes=' +
      Utilities.newBlob(output).getBytes().length + '; outcome=' +
      (result && result.document ? 'document' : result && result.sections ? 'form' :
       result && result.deny ? 'denied' : result && result.saved ? 'saved' :
       result && result.wait ? 'pending' : 'unavailable'));
    return output;
  } catch (_) {
    console.warn('Rosehaven: resource delivery failed');
    return JSON.stringify({unavailable:true});
  }
}
