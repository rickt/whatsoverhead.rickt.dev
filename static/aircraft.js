function airportUrl(code, landing) {
    const params = new URLSearchParams();
    if (code) params.set('code', code);
    if (landing) params.set('mode', 'landing');
    const query = params.toString();
    return '/static/takingoff/airport.html' + (query ? '?' + query : '');
}

function showTrafficLinks(code, mode) {
    const nav = document.getElementById('traffic');
    document.getElementById('overheadLink').href = code ? '/?code=' + encodeURIComponent(code) : '/';
    document.getElementById('departuresLink').href = airportUrl(code, false);
    document.getElementById('landingLink').href = airportUrl(code, true);
    document.getElementById(mode + 'Link').setAttribute('aria-current', 'page');
    nav.hidden = false;
}

// Keep provider text out of URLs. Older cached rows may have no address.
function aircraftLink(label, icao) {
    if (typeof icao !== 'string' || !/^[0-9a-f]{6}$/i.test(icao)) {
        return document.createTextNode(label);
    }
    const link = document.createElement('a');
    link.href = `https://globe.adsbexchange.com/?icao=${icao.toLowerCase()}`
        + '&zoom=10&hideSidebar&trackLabels&enableLabels&extendedLabels=1';
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = label;
    link.title = 'View ' + label + ' on ADS-B Exchange';
    link.style.color = 'inherit';
    link.style.textUnderlineOffset = '0.18em';
    return link;
}

function addText(parent, tag, text, className = '') {
    const el = document.createElement(tag);
    el.className = className;
    el.textContent = text;
    parent.appendChild(el);
    return el;
}

function createPanel(title, subtitle) {
    const panel = document.createElement('div');
    panel.className = 'panel';
    const header = addText(panel, 'div', '', 'panel-header');
    addText(header, 'h2', title, 'panel-title');
    if (subtitle) addText(header, 'p', subtitle, 'panel-subtitle');
    return { panel, content: addText(panel, 'div', '') };
}

function addMapLink(panel, lat, lon, zoom, label) {
    const link = addText(panel, 'a', label, 'link-centered');
    link.href = `https://globe.adsbexchange.com/?lat=${lat}&lon=${lon}&zoom=${zoom}`;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
}

function aircraftDescription(flight) {
    const model = flight.desc
        .replace(/^(BOEING|AIRBUS|EMBRAER|CESSNA|BOMBARDIER|PIPER|GULFSTREAM|ROBINSON)\b/,
            name => name[0] + name.slice(1).toLowerCase())
        .replace(/^Airbus A-(\d)/, 'Airbus A$1')
        .replace(/^AEROSPATIALE\b/, 'Aérospatiale');
    return [flight.year, model].filter(Boolean).join(' ');
}

function addPosition(row, flight) {
    const position = addText(row, 'div', '', 'position');
    const distance = flight.distance_km.toFixed(1) + ' km';
    if (flight.runway) {
        const references = {threshold: 'to threshold', before_end: 'to end', past_end: 'past end'};
        addText(position, 'strong', 'Runway ' + flight.runway);
        addText(position, 'small', distance + ' ' + references[flight.distance_reference]);
        return;
    }
    const directions = ['North', 'Northeast', 'East', 'Southeast', 'South', 'Southwest', 'West', 'Northwest'];
    const direction = directions[Math.round(flight.bearing / 45) % 8];
    addText(position, 'strong', `${direction} · ${flight.bearing}°`);
    addText(position, 'small', distance + ' away');
    const speed = flight.relative_speed_knots;
    if (speed != null) {
        const movement = speed > 0 ? 'Approaching' : 'Receding';
        addText(position, 'small', speed ? `${movement} at ${Math.abs(speed)} kt` : 'Steady distance');
    }
}

function addMotion(row, flight) {
    const motion = addText(row, 'div', '', 'motion');
    const altitude = flight.altitude_ft;
    const rate = flight.vertical_rate_fpm;
    const vertical = [];
    if (altitude != null) vertical.push(altitude.toLocaleString('en-US') + ' ft');
    if (rate != null) vertical.push((rate > 0 ? '+' : '') + rate.toLocaleString('en-US') + ' ft/min');
    if (vertical.length) addText(motion, 'small', vertical.join(' · '));
    const horizontal = [];
    if (flight.speed_knots != null) horizontal.push(flight.speed_knots + ' kt');
    if (flight.track_deg != null) horizontal.push('Track ' + flight.track_deg + '°');
    if (horizontal.length) addText(motion, 'small', horizontal.join(' · '));
}

function passSummary(flight) {
    const where = flight.pass_overhead ? 'overhead' : 'nearby';
    const seconds = flight.seconds_since_pass;
    if (seconds < -3) return `Could pass ${where} in about ${-seconds} seconds`;
    if (seconds <= 3) return flight.pass_overhead ? 'Overhead now' : 'Nearby now';
    return `Likely passed ${where} about ${seconds} seconds ago at ${flight.pass_altitude_ft.toLocaleString('en-US')} ft`;
}

function flightRow(flight, recent = false) {
    const row = document.createElement('div');
    row.className = 'flight' + (recent ? '' : ' ' + flight.status);
    const identity = addText(row, 'div', '', 'identity');
    const callsign = addText(identity, 'strong', '');
    callsign.appendChild(aircraftLink(flight.flight, flight.icao));
    const name = flight.airline || flight.ownop;
    if (name) {
        const operator = addText(callsign, 'span', name, 'operator');
        operator.title = flight.airline ? 'Airline from callsign' : 'Reported owner or operator';
    }
    addText(identity, 'small', aircraftDescription(flight));
    addPosition(row, flight);
    addMotion(row, flight);
    if (recent) {
        addText(row, 'small', '', 'status').dataset.seen = flight.lastSeenAt;
    } else if (flight.status === 'possible') {
        addText(row, 'small', 'Possible departure', 'status');
    } else if (flight.seconds_since_pass != null) {
        addText(row, 'small', passSummary(flight), 'status');
    }
    return row;
}
