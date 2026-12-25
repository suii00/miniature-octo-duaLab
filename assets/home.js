(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const source = $('concept-graph-data');
  if (!source) return;
  const data = JSON.parse(source.textContent);
  const byId = new Map(data.nodes.map(node => [node.id, node]));
  const graph = $('concept-map');
  const svgNS = 'http://www.w3.org/2000/svg';

  // Projects are drawn as coloured clouds around their pages, not as points of their own.
  const PALETTE = ['#e15759', '#4e79a7', '#59a14f', '#f28e2b', '#17a2b8', '#d4a017', '#e377c2', '#9c755f', '#8c9a2b', '#7f7fd5'];
  const projects = (data.projects || []).map((project, index) => ({...project, color: PALETTE[index % PALETTE.length]}));
  const projectNames = new Set(projects.map(project => project.id));
  const memberOf = new Map();
  for (const project of projects)
    for (const page of project.pages) memberOf.set(page, [...(memberOf.get(page) || []), project]);
  const NO_PROJECT = '#6f6878';
  const colorOf = node => node.page ? ((memberOf.get(node.id) || [])[0] || {color: NO_PROJECT}).color : '#a32c38';

  // Names appear once the map is zoomed in far enough to give them room.
  const LABEL_ZOOM = 1.7;
  // The map opens flat; the 3D button turns it into a cloud that can be rotated.
  const view = {three: false, yaw: -0.5, pitch: -0.3, zoom: 1, pan: {x: 0, y: 0}};
  let hover = null;
  let focusProject = null;
  let drag = null;
  let pinch = null;
  const touches = new Map();
  let moved = false;
  let current = {nodes: [], points: new Map(), elements: new Map(), edges: [], clouds: [], names: []};

  function svg(tag, attributes, text) {
    const element = document.createElementNS(svgNS, tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function isVisible(node) {
    return !projectNames.has(node.id) && (node.page || $('show-proposals').checked);
  }

  function size() {
    return {width: graph.clientWidth || 900, height: graph.clientHeight || 520};
  }

  // Force-directed layout in two or three dimensions (Fruchterman–Reingold): linked concepts
  // pull together, all concepts push apart, and the pages of one project gather into one cloud.
  const layouts = new Map();
  function layout(nodes, dims) {
    const key = dims + '|' + nodes.map(node => node.id).join('\u0001');
    if (layouts.has(key)) return layouts.get(key);
    const ids = nodes.map(node => node.id);
    const index = new Map(ids.map((id, i) => [id, i]));
    const edges = data.edges.filter(edge => edge.every(id => index.has(id))).map(edge => edge.map(id => index.get(id)));
    const groups = projects.map(project => project.pages.filter(id => index.has(id)).map(id => index.get(id))).filter(g => g.length);
    const n = ids.length;
    // Deterministic start on a Fibonacci sphere (or disc), so the map is the same on every visit.
    const pos = ids.map((_, i) => {
      const a = i * 2.399963;
      if (dims === 2) { const r = Math.sqrt((i + 0.5) / Math.max(n, 1)); return [Math.cos(a) * r, Math.sin(a) * r, 0]; }
      const y = 1 - 2 * (i + 0.5) / Math.max(n, 1), r = Math.sqrt(1 - y * y);
      return [Math.cos(a) * r, y, Math.sin(a) * r];
    });
    const k = dims === 2 ? 1.8 * Math.sqrt(4 / Math.max(n, 1)) : 1.6 * Math.cbrt(4 / Math.max(n, 1));
    let temperature = 0.3;
    for (let step = 0; step < 450; step++) {
      const force = pos.map(() => [0, 0, 0]);
      for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
        const d = [0, 1, 2].map(c => pos[i][c] - pos[j][c]);
        const f = k * k / Math.max(d[0] * d[0] + d[1] * d[1] + d[2] * d[2], 1e-4);
        for (let c = 0; c < 3; c++) { force[i][c] += d[c] * f; force[j][c] -= d[c] * f; }
      }
      for (const [i, j] of edges) {
        const d = [0, 1, 2].map(c => pos[i][c] - pos[j][c]);
        const f = Math.max(Math.hypot(...d), 1e-3) / k;
        for (let c = 0; c < 3; c++) { force[i][c] -= d[c] * f; force[j][c] += d[c] * f; }
      }
      // Each cloud draws its pages in and keeps clear of the other clouds.
      const centers = groups.map(group => [0, 1, 2].map(c => group.reduce((s, i) => s + pos[i][c], 0) / group.length));
      groups.forEach((group, g) => {
        for (const i of group) for (let c = 0; c < 3; c++) force[i][c] -= (pos[i][c] - centers[g][c]) * 0.9;
        centers.forEach((other, h) => {
          if (h === g) return;
          for (const i of group) {
            if (groups[h].includes(i)) continue;
            const d = [0, 1, 2].map(c => pos[i][c] - other[c]), len = Math.hypot(...d) || 1e-3, gap = 4 * k - len;
            if (gap > 0) for (let c = 0; c < 3; c++) force[i][c] += d[c] / len * gap * 3;
          }
        });
      });
      for (let i = 0; i < n; i++) {
        for (let c = 0; c < 3; c++) force[i][c] -= pos[i][c] * 1.2;  // gravity keeps loose concepts near
        const len = Math.hypot(...force[i]) || 1, move = Math.min(len, temperature);
        for (let c = 0; c < dims; c++) pos[i][c] += force[i][c] / len * move;
      }
      temperature *= 0.985;
    }
    const center = [0, 1, 2].map(c => pos.reduce((s, p) => s + p[c], 0) / Math.max(n, 1));
    // Scale by the bulk of the map, not by its farthest stray point.
    const distances = pos.map(p => Math.hypot(p[0] - center[0], p[1] - center[1], p[2] - center[2])).sort((a, b) => a - b);
    const radius = Math.max(distances[Math.floor((distances.length - 1) * 0.9)] || 0, 1e-6);
    const points = new Map(ids.map((id, i) => [id, pos[i].map((v, c) => (v - center[c]) / radius)]));
    layouts.set(key, points);
    return points;
  }

  // Flat: place the plane in the panel. 3D: rotate about the centre, then look at it in perspective.
  function project([x, y, z]) {
    const {width, height} = size();
    if (!view.three) {
      const sx = Math.min(width * 0.45, height * 0.44 * 1.6), sy = Math.min(height * 0.42, width * 0.45 * 1.6);
      return {x: width / 2 + view.pan.x + x * sx * view.zoom, y: height / 2 + view.pan.y + y * sy * view.zoom, depth: 0, scale: 1};
    }
    const cy = Math.cos(view.yaw), sy = Math.sin(view.yaw), cp = Math.cos(view.pitch), sp = Math.sin(view.pitch);
    const x1 = x * cy + z * sy, z1 = -x * sy + z * cy;
    const y2 = y * cp - z1 * sp, z2 = y * sp + z1 * cp;
    const perspective = 3.2 / (3.2 - Math.max(-2, Math.min(2, z2)));
    const scale = Math.min(width * 0.44, height * 0.46) * view.zoom * perspective;
    return {x: width / 2 + view.pan.x + x1 * scale, y: height / 2 + view.pan.y + y2 * scale, depth: z2, scale: perspective};
  }

  function labelLines(name) {
    const words = name.split(' ');
    if (name.length < 22 || words.length === 1) return [name];
    const split = Math.ceil(words.length / 2);
    return [words.slice(0, split).join(' '), words.slice(split).join(' ')];
  }

  function target(node) {
    return node.page ? node.url : node.forum;
  }

  function build() {
    const nodes = data.nodes.filter(isVisible);
    const points = layout(nodes, view.three ? 3 : 2);
    const defs = svg('defs', {});
    for (const [i, project] of projects.entries()) {
      const gradient = svg('radialGradient', {id: `cloud-${i}`});
      gradient.append(svg('stop', {offset: '0', 'stop-color': project.color, 'stop-opacity': '.34'}),
        svg('stop', {offset: '.55', 'stop-color': project.color, 'stop-opacity': '.13'}),
        svg('stop', {offset: '1', 'stop-color': project.color, 'stop-opacity': '0'}));
      defs.append(gradient);
    }
    const clouds = [], edges = [], elements = new Map();
    $('graph-clouds').replaceChildren(defs);
    $('graph-edges').replaceChildren();
    $('graph-nodes').replaceChildren();
    for (const node of nodes)
      for (const projectItem of memberOf.get(node.id) || []) {
        const blob = svg('circle', {fill: `url(#cloud-${projects.indexOf(projectItem)})`, class: 'cloud'});
        $('graph-clouds').append(blob);
        clouds.push({node, project: projectItem, element: blob});
      }
    for (const edge of data.edges.filter(edge => edge.every(id => points.has(id)))) {
      const line = svg('line', {class: 'graph-edge'});
      $('graph-edges').append(line);
      edges.push({ends: edge, element: line});
    }
    for (const node of nodes) {
      // One click opens the concept: its page, or its forum while the page is unwritten.
      const group = svg('a', {
        href: target(node),
        class: `graph-node${node.page ? '' : ' missing'}`,
        'aria-label': `${node.label || node.id}, ${node.page ? 'page' : 'no page yet'}`,
      });
      group.append(svg('circle', {r: 16, fill: 'transparent', 'pointer-events': 'all'}));
      group.append(svg('circle', {r: node.page ? 6 : 5, class: 'point', fill: node.page ? colorOf(node) : '#fff', stroke: colorOf(node)}));
      const text = svg('text', {y: 20});
      labelLines(node.label || node.id).forEach((line, index) => text.append(svg('tspan', {x: 0, dy: index ? 16 : 0}, line)));
      group.append(text);
      group.addEventListener('click', event => { if (moved) event.preventDefault(); });
      group.addEventListener('dragstart', event => event.preventDefault());
      for (const type of ['pointerenter', 'focus']) group.addEventListener(type, () => { hover = node.id; draw(); });
      for (const type of ['pointerleave', 'blur']) group.addEventListener(type, () => { if (hover === node.id) { hover = null; draw(); } });
      $('graph-nodes').append(group);
      elements.set(node.id, {group, text, lines: labelLines(node.label || node.id)});
    }
    // Each cloud carries its project's name at the centre of its pages, as in the kobin star map.
    const names = [];
    $('graph-names').replaceChildren();
    for (const projectItem of projects) {
      const members = projectItem.pages.filter(id => points.has(id));
      if (!members.length) continue;
      const center = [0, 1, 2].map(c => members.reduce((sum, id) => sum + points.get(id)[c], 0) / members.length);
      const text = svg('text', {class: 'cloud-name', fill: projectItem.color}, projectItem.label || projectItem.id);
      $('graph-names').append(text);
      names.push({project: projectItem, center, text});
    }
    current = {nodes, points, elements, edges, clouds, names};
    $('graph-empty').hidden = nodes.length > 0;
    $('unwritten-legend').hidden = !$('show-proposals').checked;
    updatePicker();
    draw();
  }

  function draw() {
    const {width, height} = size();
    graph.setAttribute('viewBox', `0 0 ${width} ${height}`);
    const screen = new Map();
    for (const node of current.nodes) screen.set(node.id, project(current.points.get(node.id)));
    const fade = p => view.three ? Math.max(0.3, Math.min(1, 0.68 + p.depth * 0.32)) : 1;
    const inFocus = node => !focusProject || (memberOf.get(node.id) || []).includes(focusProject);
    for (const cloud of current.clouds) {
      const p = screen.get(cloud.node.id);
      const dim = focusProject && cloud.project !== focusProject;
      cloud.element.setAttribute('cx', p.x); cloud.element.setAttribute('cy', p.y);
      cloud.element.setAttribute('r', 58 * p.scale * Math.sqrt(view.zoom));
      cloud.element.setAttribute('opacity', dim ? 0.12 : fade(p));
    }
    for (const edge of current.edges) {
      const [a, b] = edge.ends.map(id => screen.get(id));
      const active = hover !== null && edge.ends.includes(hover);
      const dim = focusProject && !edge.ends.every(id => inFocus(byId.get(id)));
      edge.element.setAttribute('x1', a.x); edge.element.setAttribute('y1', a.y);
      edge.element.setAttribute('x2', b.x); edge.element.setAttribute('y2', b.y);
      edge.element.classList.toggle('active', active);
      edge.element.style.strokeOpacity = active ? '' : String((dim ? 0.08 : 0.4) * Math.min(fade(a), fade(b)));
    }
    // Names are placed front to back and skipped where they would cover a nearer one.
    const placed = [];
    const claim = (x, y, w, h) => {
      const box = [x - w / 2, y, x + w / 2, y + h];
      if (placed.some(b => !(box[2] < b[0] || box[0] > b[2] || box[3] < b[1] || box[1] > b[3]))) return false;
      placed.push(box);
      return true;
    };
    // Priority: the concept under the pointer, then the cloud names, then the other concepts.
    if (hover !== null) {
      const p = screen.get(hover), item = current.elements.get(hover);
      const w = Math.max(...item.lines.map(l => l.length)) * 7.4;
      placed.push([p.x - w / 2, p.y, p.x + w / 2, p.y + item.lines.length * 18 + 6]);
    }
    for (const name of [...current.names].sort((a, b) => project(b.center).depth - project(a.center).depth)) {
      const p = project(name.center), w = (name.project.label || name.project.id).length * 7.6;
      const dim = focusProject && name.project !== focusProject;
      const show = !dim && p.x - w / 2 > 4 && p.x + w / 2 < width - 4 && claim(p.x, p.y - 12, w + 10, 22);
      name.text.setAttribute('x', p.x); name.text.setAttribute('y', p.y);
      name.text.style.display = show ? '' : 'none';
      name.text.style.opacity = fade(p);
    }
    const order = [...current.nodes].sort((a, b) => (b.id === hover) - (a.id === hover) || screen.get(b.id).depth - screen.get(a.id).depth);
    for (const node of order) {
      const p = screen.get(node.id), item = current.elements.get(node.id);
      const nodeScale = Math.max(0.7, Math.min(1.2, p.scale * Math.cbrt(view.zoom)));
      item.group.setAttribute('transform', `translate(${p.x},${p.y}) scale(${nodeScale})`);
      item.group.style.opacity = inFocus(node) ? fade(p) : 0.15;
      const width = Math.max(...item.lines.map(l => l.length)) * 7.4 * nodeScale;
      const show = node.id === hover || ((view.zoom >= LABEL_ZOOM || focusProject) && inFocus(node)
        && p.x - width / 2 > 4 && p.x + width / 2 < size().width - 4 && claim(p.x, p.y + 8 * nodeScale, width + 8, item.lines.length * 16 * nodeScale + 6));
      if (node.id === hover) placed.push([p.x - width / 2, p.y, p.x + width / 2, p.y + item.lines.length * 16 * nodeScale + 6]);
      item.group.classList.toggle('labelled', show);
      item.group.classList.toggle('hovered', node.id === hover);
    }
    $('graph-hint').hidden = view.zoom >= LABEL_ZOOM || !current.nodes.length;
  }

  // Zoom about a point of the map, so what is under the cursor stays there.
  function zoomAt(factor, point) {
    const {width, height} = size();
    const next = Math.min(6, Math.max(0.6, view.zoom * factor));
    const x = (point ? point.x : width / 2) - width / 2, y = (point ? point.y : height / 2) - height / 2;
    view.pan = {x: x - (x - view.pan.x) * next / view.zoom, y: y - (y - view.pan.y) * next / view.zoom};
    view.zoom = next;
    draw();
  }

  function rotate(dx, dy) {
    if (!view.three) { view.pan.x -= dx * 200; view.pan.y -= dy * 200; draw(); return; }
    view.yaw += dx;
    view.pitch = Math.max(-1.35, Math.min(1.35, view.pitch + dy));
    draw();
  }

  function reset() {
    Object.assign(view, {yaw: -0.5, pitch: -0.3, zoom: 1, pan: {x: 0, y: 0}});
    draw();
  }

  function setThree(three) {
    view.three = three;
    Object.assign(view, {yaw: -0.5, pitch: -0.3, zoom: 1, pan: {x: 0, y: 0}});
    $('view-3d').setAttribute('aria-pressed', String(three));
    $('graph-hint').textContent = three ? 'Drag to turn · zoom in for names' : 'Zoom in for names';
    build();
  }
  $('view-3d').addEventListener('click', () => setThree(!view.three));

  // The legend names each colour; pointing at a project brings its cloud forward.
  function showProject(project) {
    focusProject = project || null;
    for (const chip of $('project-legend').children) chip.classList.toggle('active', !!project && chip.dataset.id === project.id);
    draw();
  }
  if (projects.length) {
    for (const project of projects) {
      const chip = document.createElement('a');
      chip.href = byId.get(project.id)?.url || '#';
      chip.dataset.id = project.id;
      chip.innerHTML = `<i style="background:${project.color}"></i>`;
      chip.append(project.label || project.id);
      for (const type of ['pointerenter', 'focus']) chip.addEventListener(type, () => showProject(project));
      for (const type of ['pointerleave', 'blur']) chip.addEventListener(type, () => showProject(hashProject()));
      $('project-legend').append(chip);
    }
    $('project-legend').hidden = false;
  }
  const hashProject = () => projects.find(p => p.id === decodeURIComponent(location.hash.slice(1)));
  window.addEventListener('hashchange', () => showProject(hashProject()));

  $('show-proposals').addEventListener('change', build);
  $('zoom-in').addEventListener('click', () => zoomAt(1.3));
  $('zoom-out').addEventListener('click', () => zoomAt(1 / 1.3));
  $('fit-graph').addEventListener('click', reset);
  // Mouse wheel and trackpad pinch (which arrives as ctrl+wheel) zoom the map.
  graph.addEventListener('wheel', event => {
    event.preventDefault();
    const speed = event.ctrlKey ? 0.01 : 0.002;
    zoomAt(Math.exp(-event.deltaY * (event.deltaMode ? 20 : 1) * speed), pointer(event));
  }, {passive: false});

  function pointer(event) {
    const box = graph.getBoundingClientRect();
    return {x: event.clientX - box.left, y: event.clientY - box.top};
  }
  function pinchState() {
    const [a, b] = [...touches.values()];
    return {distance: Math.hypot(a.x - b.x, a.y - b.y) || 1, x: (a.x + b.x) / 2, y: (a.y + b.y) / 2};
  }
  // One finger or the mouse turns the map; two fingers move and zoom it.
  graph.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    touches.set(event.pointerId, pointer(event));
    if (touches.size === 2) { pinch = pinchState(); drag = null; moved = true; return; }
    drag = {point: pointer(event), last: pointer(event), pan: event.shiftKey};
    moved = false;
  });
  window.addEventListener('pointermove', event => {
    if (touches.has(event.pointerId)) touches.set(event.pointerId, pointer(event));
    if (pinch && touches.size === 2) {
      const now = pinchState();
      view.pan.x += now.x - pinch.x; view.pan.y += now.y - pinch.y;
      zoomAt(now.distance / pinch.distance, now);
      pinch = now;
      return;
    }
    if (!drag) return;
    const point = pointer(event);
    if (Math.abs(point.x - drag.point.x) + Math.abs(point.y - drag.point.y) > 6) moved = true;
    if (!moved) return;
    const dx = point.x - drag.last.x, dy = point.y - drag.last.y;
    drag.last = point;
    if (drag.pan || !view.three) { view.pan.x += dx; view.pan.y += dy; draw(); }
    else rotate(dx * 0.006, dy * 0.006);
  });
  const finishDrag = event => {
    touches.delete(event.pointerId);
    pinch = null; drag = null;
    if (!touches.size) setTimeout(() => { moved = false; }, 0);
  };
  window.addEventListener('pointerup', finishDrag);
  window.addEventListener('pointercancel', finishDrag);
  graph.addEventListener('keydown', event => {
    if (event.target !== graph) return;
    const delta = {ArrowLeft: [-0.12, 0], ArrowRight: [0.12, 0], ArrowUp: [0, -0.12], ArrowDown: [0, 0.12]}[event.key];
    if (delta) { event.preventDefault(); rotate(...delta); }
    if (event.key === 'Escape') reset();
    if (event.key === '+' || event.key === '=') $('zoom-in').click();
    if (event.key === '-') $('zoom-out').click();
  });

  function updatePicker() {
    const picker = $('concept-picker');
    picker.replaceChildren(new Option('Go to a page…', ''));
    for (const [label, nodes] of [
      ['Projects', data.nodes.filter(node => node.page && projectNames.has(node.id))],
      ['Pages', data.nodes.filter(node => node.page && !projectNames.has(node.id))],
      ['Not written yet', data.nodes.filter(node => !node.page && isVisible(node))],
    ]) {
      if (!nodes.length) continue;
      const group = document.createElement('optgroup');
      group.label = label;
      for (const node of nodes) group.append(new Option(node.label || node.id, node.id));
      picker.append(group);
    }
    picker.disabled = picker.options.length < 2;
    picker.selectedIndex = 0;
  }
  $('concept-picker').addEventListener('change', event => {
    const node = byId.get(event.target.value);
    if (node) location.href = target(node);
  });
  $('show-proposals').parentElement.hidden = !data.nodes.some(node => !node.page);
  new ResizeObserver(draw).observe(graph);
  build();
  showProject(hashProject());
})();
