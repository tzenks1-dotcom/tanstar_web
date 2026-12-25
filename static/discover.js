(() => {
  const grid = document.getElementById('listing-grid');
  const count = document.getElementById('result-count');
  const empty = document.getElementById('listing-empty');
  const error = document.getElementById('listing-error');
  const q = document.getElementById('f-q');
  const type = document.getElementById('f-type');
  const price = document.getElementById('f-price');
  const savedToggle = document.getElementById('saved-toggle');
  const t = window.tsTr || (x => x);
  let saved = new Set();
  try { saved = new Set(JSON.parse(localStorage.getItem('tanstar-saved') || '[]')); } catch (_) {}
  async function savedApi(body) {
    const response = await fetch('/api/saved-properties', body ? {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
    } : {});
    if (!response.ok) throw new Error('Saved properties unavailable');
    return response.json();
  }
  async function syncSaved() {
    if (!window.TANSTAR_IDENTITY) return;
    try {
      let data = await savedApi();
      if (!data.initialized) data = await savedApi({action:'import', ids:[...saved]});
      saved = new Set(data.ids);
      localStorage.removeItem('tanstar-saved');
      render();
    } catch (_) {}
  }
  async function changeSaved(id) {
    const wasSaved = saved.has(id);
    if (wasSaved) saved.delete(id); else saved.add(id);
    render();
    if (window.TANSTAR_IDENTITY) {
      try {
        const data = await savedApi({action:wasSaved ? 'remove' : 'save', room_id:id});
        saved = new Set(data.ids);
      } catch (_) {
        if (wasSaved) saved.add(id); else saved.delete(id);
        alert(t('Saved properties') + ': ' + t('Listings unavailable'));
      }
      render();
    } else {
      try { localStorage.setItem('tanstar-saved', JSON.stringify([...saved])); } catch (_) {}
    }
  }
  let savedOnly = new URLSearchParams(location.search).get('saved') === '1';
  const landmark = document.getElementById('near-landmark');
  const radius = document.getElementById('near-radius');
  const landmarks = {msu: [-19.4625, 29.7930], cbd: [-19.4500, 29.8167], industrial: [-19.4610, 29.8370]};
  let customPoint = null;
  function activePoint() {
    return landmark.value === 'custom' ? customPoint : landmarks[landmark.value];
  }
  const customBox = document.getElementById('custom-destination');
  const destinationStatus = document.getElementById('destination-status');
  document.getElementById('destination-search').addEventListener('click', async () => {
    const query = document.getElementById('destination-query').value.trim();
    if (!query) return;
    destinationStatus.textContent = 'Searching…';
    try {
      const res = await fetch('https://nominatim.openstreetmap.org/search?format=json&limit=1&countrycodes=zw&q=' +
        encodeURIComponent(query + ', Gweru, Zimbabwe'));
      if (!res.ok) throw new Error();
      const places = await res.json();
      if (!places.length) { customPoint = null; destinationStatus.textContent = 'No match found.'; render(); return; }
      customPoint = [Number(places[0].lat), Number(places[0].lon)];
      destinationStatus.textContent = places[0].display_name;
      render();
    } catch (_) { destinationStatus.textContent = 'Destination search unavailable.'; }
  });
  function distanceKm(lat1, lon1, lat2, lon2) {
    const rad = x => x * Math.PI / 180;
    const a = Math.sin(rad(lat2-lat1)/2)**2 + Math.cos(rad(lat1))*Math.cos(rad(lat2))*Math.sin(rad(lon2-lon1)/2)**2;
    return 6371 * 2 * Math.asin(Math.min(1, Math.sqrt(a)));
  }
  let rooms = [];
  let details = {};
  let compared = [];
  try { compared = JSON.parse(localStorage.getItem('tanstar-compare') || '[]'); } catch (_) {}
  const flags = ['furnished','water','electricity','student'];
  const compareLink = document.getElementById('compare-link');
  function updateCompare() {
    const params = new URLSearchParams();
    compared.forEach(id => params.append('id', id));
    compareLink.href = '/compare?' + params;
    compareLink.textContent = t('Compare selected') + ' (' + compared.length + ')';
    try { localStorage.setItem('tanstar-compare', JSON.stringify(compared)); } catch (_) {}
  }
  flags.forEach(f => document.getElementById('filter-' + f).addEventListener('change', render));
  updateCompare();
  let requestNumber = 0;
  const art = document.currentScript.src.replace(/discover\.js$/, 'house-card.svg');
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function render() {
    grid.replaceChildren();
    let visible = savedOnly ? rooms.filter(r => saved.has(r.id)) : rooms;
    if (activePoint()) {
      const [lat, lng] = activePoint();
      visible = visible.filter(r => distanceKm(lat, lng, r.lat, r.lng) <= Number(radius.value));
    }
    flags.forEach(f => {
      if (document.getElementById('filter-' + f).checked) visible = visible.filter(r => details[r.id] && details[r.id][f]);
    });
    count.textContent = visible.length + ' ' + t(visible.length === 1 ? 'property found' : 'properties found');
    empty.hidden = visible.length > 0;
    empty.textContent = t(savedOnly ? 'No saved rentals match these filters.' : 'No matching rentals. Try changing your filters.');
    visible.forEach(r => {
      const card = el('article', 'listing-card');
      const media = el('div', 'listing-media');
      const img = el('img');
      img.alt = r.photo_url ? r.title : 'Illustration of a house';
      if (!document.body.classList.contains('low-data')) img.src = r.photo_url || art;
      img.loading = 'lazy';
      img.addEventListener('error', () => { if (img.src !== art) img.src = art; });
      if (!document.body.classList.contains('low-data')) media.append(img);
      const badge = el('span', 'media-badge', t(r.type));
      media.append(badge);
      if (details[r.id] && details[r.id].featured_until &&
          details[r.id].featured_until >= new Date().toISOString().slice(0,10)) {
        media.append(el('span','featured-badge',t('Featured')));
      }
      const save = el('button', 'save-button', saved.has(r.id) ? '♥' : '♡');
      save.type = 'button';
      save.setAttribute('aria-label', saved.has(r.id) ? 'Remove from saved' : 'Save property');
      save.setAttribute('aria-pressed', String(saved.has(r.id)));
      save.addEventListener('click', () => {
        changeSaved(r.id);
      });
      media.append(save);
      const body = el('div', 'listing-body');
      body.append(el('div', 'listing-location', r.city + ' · ' + r.address));
      const title = el('h3', '', r.title);
      body.append(title);
      const facts = el('div', 'listing-facts', r.size_sqft + ' sqft · ' + (r.available || 'Ask about availability'));
      body.append(facts);
      const bottom = el('div', 'listing-bottom');
      const cost = el('div', 'listing-price', 'US$' + r.price);
      cost.append(el('small', '', ' / month'));
      bottom.append(cost);
      const link = el('a', 'listing-link', t('View details →'));
      link.href = '/room/' + encodeURIComponent(r.id);
      bottom.append(link);
      const compare = el('button', 'btn-outline', compared.includes(r.id) ? t('Remove compare') : t('Compare'));
      compare.type = 'button';
      compare.onclick = () => {
        if (compared.includes(r.id)) compared = compared.filter(id => id !== r.id);
        else if (compared.length < 4) compared.push(r.id);
        else { compare.textContent = 'Maximum 4 selected'; return; }
        updateCompare(); render();
      };
      body.append(bottom, compare);
      if (activePoint()) {
        const [lat,lng] = activePoint();
        const route = el('button','btn-outline',t('Estimate driving distance'));
        const result = el('span','muted','');
        route.onclick = async () => {
          result.textContent = t('Loading…');
          try {
            const url = 'https://router.project-osrm.org/route/v1/driving/' + r.lng + ',' + r.lat + ';' + lng + ',' + lat + '?overview=false';
            const data = await (await fetch(url)).json();
            if (!data.routes || !data.routes.length) throw new Error();
            result.textContent = (data.routes[0].distance/1000).toFixed(1) + ' km by road (estimate)';
          } catch (_) { result.textContent = t('Route estimate unavailable.'); }
        };
        body.append(route, result);
      }
      card.append(media, body);
      grid.append(card);
    });
  }
  async function load() {
    const seq = ++requestNumber;
    const params = new URLSearchParams();
    if (q.value.trim()) params.set('q', q.value.trim());
    if (type.value) params.set('type', type.value);
    if (price.value) params.set('max_price', price.value);
    error.hidden = true;
    try {
      const res = await fetch('/api/rooms?' + params);
      if (!res.ok) throw new Error('load failed');
      const data = await res.json();
      if (seq !== requestNumber) return;
      rooms = data;
      try { details = await (await fetch('/api/discovery-details')).json(); } catch (_) { details = {}; }
      render();
    } catch (_) {
      if (seq !== requestNumber) return;
      grid.replaceChildren();
      count.textContent = 'Listings unavailable';
      empty.hidden = true;
      error.hidden = false;
    }
  }
  function categories() {
    document.querySelectorAll('.category').forEach(b => b.classList.toggle('active', b.dataset.type === type.value));
  }
  document.getElementById('search-form').addEventListener('submit', e => { e.preventDefault(); load(); });
  type.addEventListener('change', () => { categories(); load(); });
  document.querySelectorAll('.category').forEach(b => b.addEventListener('click', () => {
    type.value = b.dataset.type; categories(); load();
  }));
  savedToggle.addEventListener('click', () => {
    savedOnly = !savedOnly;
    savedToggle.setAttribute('aria-pressed', String(savedOnly));
    savedToggle.classList.toggle('selected', savedOnly);
    render();
  });
  savedToggle.setAttribute('aria-pressed', String(savedOnly));
  savedToggle.classList.toggle('selected', savedOnly);
  landmark.addEventListener('change', () => {
    customBox.hidden = landmark.value !== 'custom';
    render();
  });
  radius.addEventListener('change', render);
  syncSaved().finally(load);
})();
