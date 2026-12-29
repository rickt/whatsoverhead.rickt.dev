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
    const overhead = flight.sky?.elevation_deg >= 80;
    addText(position, 'strong', overhead ? 'Overhead' : `${direction} · ${flight.bearing}°`);
    addText(position, 'small', distance + ' away');
    const speed = flight.relative_speed_knots;
    if (speed != null) {
        const movement = speed > 0 ? 'Approaching' : 'Receding';
        addText(position, 'small', speed ? `${movement} at ${Math.abs(speed)} kt` : 'Steady distance');
    }
}

// A font without flag support draws two separate regional indicators.
function supportsFlags() {
    const ctx = document.createElement('canvas').getContext('2d');
    if (!ctx) return false;
    ctx.font = '24px system-ui';
    return ctx.measureText('🇬🇧').width < ctx.measureText('🇬').width + ctx.measureText('🇧').width;
}

const showFlags = supportsFlags();

function addRoute(row, route) {
    const {origin, destination} = route;
    const line = addText(row, 'div', '', 'flight-route');
    const flag = country => showFlags && /^[A-Z]{2}$/.test(country)
        ? String.fromCodePoint(...Array.from(country, ch => ch.charCodeAt(0) + 127397)) + ' ' : '';
    for (const airport of [origin, destination]) {
        if (airport === destination) addText(line, 'span', '→', 'muted');
        const stop = addText(line, 'span', '');
        addText(stop, 'b', flag(airport.country) + airport.code);
        addText(stop, 'span', ' ' + airport.city);
    }
    const estimate = addText(line, 'span', 'Estimated', 'muted');
    estimate.title = 'Route estimated from the callsign';
}

// North is up. The centre is directly overhead. The nose follows ground track.
function skyCompass(flight) {
    function svg(tag, attrs) {
        const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
        for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
        return node;
    }
    const rose = svg('svg', {viewBox: '-58 -58 116 116', 'aria-hidden': true, class: 'sky-compass'});
    rose.append(svg('circle', {r: 40, fill: 'none', stroke: 'currentColor', opacity: 0.36}));
    for (let i = 0; i < 24; i++) {
        rose.append(svg('path', {d: i % 3 ? 'M0 -40v3' : 'M0 -40v6',
            stroke: 'currentColor', opacity: i % 3 ? 0.4 : 0.9, transform: `rotate(${i * 15})`}));
    }
    for (const [label, x, y] of [['N', 0, -46], ['E', 51, 4], ['S', 0, 55], ['W', -51, 4]]) {
        const text = svg('text', {x, y, 'text-anchor': 'middle', fill: 'currentColor'});
        text.textContent = label;
        rose.append(text);
    }
    const angle = flight.bearing * Math.PI / 180;
    const radius = (90 - flight.sky.elevation_deg) / 90 * 32;
    const x = radius * Math.sin(angle), y = -radius * Math.cos(angle);
    if (radius > 11) {
        rose.append(svg('line', {x1: 0, y1: 0, x2: x, y2: y, stroke: 'currentColor', 'stroke-dasharray': '2 2'}));
        rose.append(svg('circle', {r: 2, fill: 'currentColor'}));
    }
    const lastKnown = Number.isFinite(flight.sky.last_known_age_s);
    const marker = svg('g', {class: 'sky-marker', transform: `translate(${x} ${y})`});
    if (lastKnown) {
        marker.classList.add('last-known', 'muted');
        marker.append(svg('circle', {r: 12, fill: 'var(--chatbox-background)',
            stroke: 'currentColor', 'stroke-dasharray': '3.5 2.8'}));
    }
    if (Number.isFinite(flight.track_deg) && flight.speed_knots >= 5) {
        marker.append(svg('path', {d: 'M0 -10 Q2 -10 2 -3 L10 2 V4 L2 2 L1.5 7 L4 9 V10 L0 9 L-4 10 V9 L-1.5 7 L-2 2 L-10 4 V2 L-2 -3 Q-2 -10 0 -10Z',
            transform: `rotate(${flight.track_deg})`}));
    } else {
        marker.append(svg('circle', {r: 5}));
    }
    rose.append(marker);
    return rose;
}

function addLastKnownLabel(copy, initialAge) {
    const label = addText(copy, 'b', 'Last known position');
    const age = addText(label, 'span', '', 'position-age muted');
    age.setAttribute('aria-live', 'off');
    const start = Date.now();
    function update() {
        const seconds = initialAge + Math.floor((Date.now() - start) / 1000);
        const elapsed = seconds < 60 ? seconds + 's' : Math.floor(seconds / 60) + 'm';
        age.textContent = elapsed + ' ago';
    }
    update();
    const timer = setInterval(() => {
        if (!age.isConnected) clearInterval(timer);
        else update();
    }, 1000);
}

function addSkyGuide(row, flight) {
    const sky = flight.sky;
    const guide = addText(row, 'div', '', 'sky-guide');
    guide.appendChild(skyCompass(flight));
    const copy = addText(guide, 'div', '');
    const angle = sky.elevation_deg + '°';
    if (Number.isFinite(sky.last_known_age_s)) {
        addLastKnownLabel(copy, sky.last_known_age_s);
        addText(copy, 'small', angle + ' above the horizon', 'muted');
        return;
    }
    addText(copy, 'b', sky.look);
    addText(copy, 'small', sky.height
        ? sky.height[0].toUpperCase() + sky.height.slice(1) + ' (' + angle + ')'
        : angle + ' above the horizon', 'muted');
    if (sky.motion) addText(copy, 'small', 'Moving ' + sky.motion);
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
    return `Likely passed ${where} about ${seconds} seconds ago at ${flight.pass_altitude_ft.toLocaleString('en-US')}\u00a0ft`;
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
    if (flight.route) addRoute(row, flight.route);
    if (recent) {
        addText(row, 'small', '', 'status').dataset.seen = flight.lastSeenAt;
    } else if (flight.status === 'possible') {
        addText(row, 'small', 'Possible departure', 'status');
    } else if (flight.seconds_since_pass != null) {
        addText(row, 'small', passSummary(flight), 'status');
    }
    if (flight.sky) addSkyGuide(row, flight);
    return row;
}
