// Keep provider text out of URLs. Older cached rows may have no address.
function aircraftLink(label, icao) {
    if (typeof icao !== 'string' || !/^[0-9a-f]{6}$/i.test(icao)) {
        return document.createTextNode(label);
    }
    const link = document.createElement('a');
    link.href = 'https://globe.adsbexchange.com/?icao=' + icao.toLowerCase();
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = label;
    link.title = 'View ' + label + ' on ADS-B Exchange';
    link.style.color = 'inherit';
    link.style.textUnderlineOffset = '0.18em';
    return link;
}
