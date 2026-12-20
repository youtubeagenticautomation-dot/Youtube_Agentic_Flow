import React, {useCallback, useEffect, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {createPortal} from 'react-dom';
import {HashRouter, Route, Routes, useLocation, useNavigate} from 'react-router-dom';
import htm from 'htm';

const html = htm.bind(React.createElement);
const niches = ['Lifestyle', 'Technology', 'Education', 'Business', 'Finance', 'Health & fitness', 'Entertainment', 'Travel'];
const steps = ['Brief', 'Storyboard', 'Format', 'Review'];

function App() {
  const routerLocation = useLocation();
  const navigate = useNavigate();
  const view = routerLocation.pathname === '/cinematic-studio' ? 'cinematic' : routerLocation.pathname === '/animation-studio' ? 'animation' : 'studio';
  const [flowOpen, setFlowOpen] = useState(false);
  const [form, setForm] = useState({step: 1, niche: 'Lifestyle', topic: '', source: 'generate', script: '', format: 'shorts', resolution: '720p', loading: false, busy: false});
  const [storyboard, setStoryboard] = useState(null);
  const [error, setError] = useState('');
  const [job, setJob] = useState(null);
  const [toast, setToast] = useState('');

  useEffect(() => {
    let active = true;
    fetch('/api/health').then(response => response.json()).then(result => {
      if (!active) return;
      document.body.classList.toggle('api-ready', Boolean(result.api_keys_ready));
      if (!result.api_keys_ready) {
        document.querySelector('#api-key-title').textContent = 'API key required';
        document.querySelector('#api-key-message').textContent = 'CreatorAI is configured to use hosted APIs only. Add the required OpenRouter key, then restart the backend.';
      }
    }).catch(() => {
      if (!active) return;
      document.body.classList.remove('api-ready');
      document.querySelector('#api-key-title').textContent = 'Backend unavailable';
      document.querySelector('#api-key-message').textContent = 'CreatorAI could not reach its backend. Start or restart the backend, then check again.';
    });
    return () => { active = false; };
  }, []);

  const showToast = useCallback(message => {
    setToast(message);
    window.clearTimeout(showToast.timer);
    showToast.timer = window.setTimeout(() => setToast(''), 3500);
  }, []);

  const openFlow = useCallback(seed => {
    if (seed?.scenes?.length) {
      setForm({step: 2, niche: seed.niche || 'Lifestyle', topic: seed.topic || seed.title || 'Reviewed storyboard', source: 'generate', script: '', format: seed.format || 'shorts', resolution: seed.resolution || '720p', loading: false, busy: false});
      setStoryboard({title: seed.title, full_script: seed.generated_script || '', scenes: seed.scenes, continuity_bible: seed.continuity_bible || {}, model: seed.text_model || 'Reviewed storyboard'});
    } else {
      setForm({step: 1, niche: 'Lifestyle', topic: '', source: 'generate', script: '', format: 'shorts', resolution: '720p', loading: false, busy: false});
      setStoryboard(null);
    }
    setError('');
    setFlowOpen(true);
  }, []);

  const selectView = useCallback(next => {
    navigate(next === 'cinematic' ? '/cinematic-studio' : next === 'animation' ? '/animation-studio' : '/studio');
    window.dispatchEvent(new CustomEvent('creatorai:view-change', {detail: {view: next}}));
  }, [navigate]);

  useEffect(() => {
    document.querySelector('#studio')?.classList.toggle('hidden', view !== 'studio');
    document.querySelector('#cinematic-studio')?.classList.toggle('hidden', view !== 'cinematic');
    document.querySelector('#animation-studio')?.classList.toggle('hidden', view !== 'animation');
    document.querySelectorAll('[data-view]').forEach(link => {
      const active = link.dataset.view === view;
      link.classList.toggle('active', active);
      if (active) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
  }, [view]);

  useEffect(() => {
    const next = routerLocation.pathname === '/cinematic-studio' ? 'cinematic' : routerLocation.pathname === '/animation-studio' ? 'animation' : 'studio';
    document.querySelectorAll('[data-view]').forEach(link => {
      const active = link.dataset.view === next;
      link.classList.toggle('active', active);
      if (active) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
  }, [routerLocation.pathname]);

  useEffect(() => {
    const updateSceneScroll = () => {
      const experience = document.querySelector('#cinematic-experience');
      const stage = document.querySelector('#cinematic-stage');
      if (!experience || !stage) return;
      const rect = experience.getBoundingClientRect();
      const travel = Math.max(1, rect.height - window.innerHeight);
      const progress = Math.max(0, Math.min(1, -rect.top / travel));
      experience.style.setProperty('--scroll-progress', progress.toFixed(3));
      stage.style.setProperty('--scroll-progress', progress.toFixed(3));
      const phase = progress < 0.2 ? 'COMPONENTS EXPLODED' : progress < 0.62 ? 'COMPONENTS ALIGNING' : 'CAMERA ASSEMBLED';
      const label = stage.querySelector('.stage-footer > span:first-child');
      if (label) label.innerHTML = `<i></i> ${phase}`;
      stage.dataset.assembly = phase.toLowerCase().replaceAll(' ', '-');
    };
    window.addEventListener('scroll', updateSceneScroll, {passive: true});
    window.addEventListener('resize', updateSceneScroll);
    updateSceneScroll();
    return () => {
      window.removeEventListener('scroll', updateSceneScroll);
      window.removeEventListener('resize', updateSceneScroll);
    };
  }, [view]);

  useEffect(() => {
    const modal = document.querySelector('#flow-modal');
    const studioJob = document.querySelector('#job-panel');
    const cinematicJob = document.querySelector('#cinematic-job-panel');
    const toastNode = document.querySelector('#toast');
    modal?.classList.toggle('hidden', !flowOpen);
    document.body.style.overflow = flowOpen ? 'hidden' : '';
    studioJob?.classList.toggle('hidden', !job);
    cinematicJob?.classList.toggle('hidden', !job);
    toastNode?.classList.toggle('show', Boolean(toast));
    return () => { if (!flowOpen) document.body.style.overflow = ''; };
  }, [flowOpen, job, toast]);

  useEffect(() => {
    const handleClick = event => {
      const create = event.target.closest('[data-create-video], #new-video');
      if (create) { event.preventDefault(); openFlow(); return; }
      const nav = event.target.closest('[data-view]');
      if (nav) { event.preventDefault(); selectView(nav.dataset.view); return; }
      if (event.target.closest('#open-review')) showToast('Create a storyboard to review the script and scene plan here.');
      if (event.target.closest('#view-all')) showToast('The content list is sample workspace data.');
    };
    const handleKey = event => { if (event.key === 'Escape' && flowOpen) setFlowOpen(false); };
    document.addEventListener('click', handleClick);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('click', handleClick);
      document.removeEventListener('keydown', handleKey);
    };
  }, [flowOpen, openFlow, selectView, showToast]);

  useEffect(() => {
    if (!job?.id || ['completed', 'failed'].includes(job.status)) return undefined;
    let cancelled = false;
    let timer;
    const poll = async () => {
      try {
        const response = await fetch(`/api/jobs/${encodeURIComponent(job.id)}`);
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || 'Unable to read the job status.');
        if (!cancelled) {
          setJob(result);
          if (result.status === 'completed') showToast('Your scene-by-scene video is ready to watch and download.');
          if (result.status === 'failed') showToast(result.error || 'Video generation stopped.');
          if (!['completed', 'failed'].includes(result.status)) timer = window.setTimeout(poll, 5000);
        }
      } catch (err) {
        if (!cancelled) {
          setJob(current => current ? {...current, poll_error: err.message} : current);
          timer = window.setTimeout(poll, 10000);
        }
      }
    };
    timer = window.setTimeout(poll, 1200);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [job?.id, job?.status, showToast]);

  const patchForm = values => setForm(current => ({...current, ...values}));
  const createStoryboard = async () => {
    setError('');
    patchForm({loading: true});
    try {
      const response = await fetch('/api/storyboards', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({niche: form.niche, topic: form.topic, source: form.source, script: form.script, format: form.format}),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Could not create the scene plan.');
      setStoryboard(data);
      patchForm({step: 2, loading: false});
    } catch (err) {
      setError(err.message);
      patchForm({loading: false});
    }
  };

  const updateScene = (index, key, value) => setStoryboard(current => ({
    ...current,
    scenes: current.scenes.map((scene, sceneIndex) => {
      if (sceneIndex !== index) return scene;
      const next = {...scene, [key]: value};
      if (['visual', 'characters', 'props', 'camera', 'continuity_from_previous'].includes(key)) {
        delete next.generated_image_id;
        delete next.generated_image_url;
        delete next.generated_image_quality;
      }
      return next;
    }),
  }));
  const updateRenderPlan = (index, key, value) => setStoryboard(current => ({
    ...current,
    scenes: current.scenes.map((scene, sceneIndex) => sceneIndex === index ? {...scene, render_plan: {...scene.render_plan, [key]: value}} : scene),
  }));
  const updateBible = (key, value) => setStoryboard(current => ({
    ...current,
    continuity_bible: {...current.continuity_bible, [key]: value},
    scenes: current.scenes.map(scene => {
      const next = {...scene};
      delete next.generated_image_id;
      delete next.generated_image_url;
      delete next.generated_image_quality;
      return next;
    }),
  }));

  const startProduction = async () => {
    if (!storyboard) return;
    setError('');
    patchForm({busy: true});
    try {
      const response = await fetch('/api/jobs', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          niche: form.niche, topic: form.topic, source: form.source, script: form.script,
          format: form.format, resolution: form.resolution, aspect_ratio: form.format === 'shorts' ? '9:16' : '16:9',
          title: storyboard.title, generated_script: storyboard.full_script, scenes: storyboard.scenes,
          continuity_bible: storyboard.continuity_bible, text_model: storyboard.model,
        }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Could not start video generation.');
      setJob(data);
      setFlowOpen(false);
      patchForm({busy: false});
      document.querySelector(view === 'cinematic' ? '#cinematic-job-panel' : '#job-panel')?.scrollIntoView({behavior: 'smooth', block: 'start'});
    } catch (err) {
      setError(err.message);
      patchForm({busy: false});
    }
  };

  const closeFlow = () => { setFlowOpen(false); setError(''); };
  const previousStep = () => { setError(''); patchForm({step: Math.max(1, form.step - 1)}); };
  const nextFromFormat = () => patchForm({step: 4});

  const portal = [];
  const modalHost = document.querySelector('#flow-modal');
  const jobHost = document.querySelector('#job-panel');
  const cinematicJobHost = document.querySelector('#cinematic-job-panel');
  const cpuPipelineHost = document.querySelector('#cpu-pipeline-react');
  const toastHost = document.querySelector('#toast');

  if (flowOpen && modalHost) portal.push(createPortal(html`<section className="flow-modal">
    <div className="flow-top"><a className="brand" href="#home"><span className="brand-mark">▶</span><span><b>creatorAI</b><small>YOUR CHANNEL, IN MOTION</small></span></a><button className="close-button" aria-label="Close" onClick=${closeFlow}>×</button></div>
    <div className="flow-progress">${steps.flatMap((name, index) => [
      html`<span key=${`step-${name}`} className=${`step ${form.step === index + 1 ? 'active' : ''} ${form.step > index + 1 ? 'done' : ''}`}><i>${form.step > index + 1 ? '✓' : index + 1}</i> ${name}</span>`,
      index < steps.length - 1 ? html`<span key=${`line-${index}`} className="progress-line"></span>` : null,
    ])}</div>
    <div className="flow-body">
      ${form.step === 1 && html`<div className="flow-step-content">
        <div className="flow-title-block"><p className="flow-kicker">STEP 1 · YOUR VIDEO IDEA</p><h2 id="flow-title">Start with a topic. Build the story.</h2><p>CreatorAI writes a script, then turns it into an editable scene-by-scene plan.</p></div>
        <label className="input-label" htmlFor="niche-select">What is your video about?</label>
        <select className="select-input" id="niche-select" value=${form.niche} onChange=${event => patchForm({niche: event.target.value})}>${niches.map(item => html`<option key=${item}>${item}</option>`)}</select>
        <label className="input-label" htmlFor="video-topic">Add a topic or angle <span className="optional-label">(required)</span></label>
        <input className="text-input" id="video-topic" maxLength="240" placeholder="e.g. a simple morning routine that actually sticks" value=${form.topic} onChange=${event => patchForm({topic: event.target.value})} />
        <p className="field-hint">Your niche guides the script. The topic gives the story a specific direction.</p>
        <details className="existing-script" open=${form.source === 'script'} onToggle=${event => patchForm({source: event.currentTarget.open ? 'script' : 'generate'})}>
          <summary>Already have a script? Use your own instead</summary>
          <textarea className="script-input" id="script-text" maxLength="12000" placeholder="Paste your narration or screenplay…" value=${form.script} onChange=${event => patchForm({script: event.target.value, source: 'script'})}></textarea>
          <div className="helper-text"><span>Your script stays the source of truth for the scene plan.</span><span>${form.script.trim() ? form.script.trim().split(/\s+/).length : 0} words</span></div>
        </details>
      </div>`}
      ${form.step === 2 && storyboard && html`<div className="flow-step-content">
        <div className="flow-title-block"><p className="flow-kicker">STEP 2 · SCENE-BY-SCENE PLAN</p><h2 id="flow-title">Review the story before rendering.</h2><p>Edit any shot. Character, prop, and visual continuity notes carry through to the next scene.</p></div>
        ${storyboard.warning && html`<div className="review-note"><b>Storyboard note</b> ${storyboard.warning}</div>`}
        <div className="storyboard-title"><label className="input-label" htmlFor="story-title">Video title</label><input id="story-title" className="text-input" value=${storyboard.title} onChange=${event => setStoryboard({...storyboard, title: event.target.value})} /></div>
        <div className="continuity-bible"><p className="flow-kicker">CONTINUITY BIBLE · APPLIED TO EVERY SHOT</p>
          <label className="input-label" htmlFor="visual-style">Visual style</label><input id="visual-style" className="text-input" value=${storyboard.continuity_bible?.visual_style || ''} onChange=${event => updateBible('visual_style', event.target.value)} />
          <label className="input-label" htmlFor="world-setting">Location and lighting</label><input id="world-setting" className="text-input" value=${storyboard.continuity_bible?.setting || ''} onChange=${event => updateBible('setting', event.target.value)} />
          <label className="input-label" htmlFor="cast-lock">Character look lock</label><textarea id="cast-lock" className="script-input compact-textarea" value=${asText(storyboard.continuity_bible?.characters)} onChange=${event => updateBible('characters', event.target.value.split('\n').filter(Boolean))} />
          <label className="input-label" htmlFor="prop-lock">Important props</label><textarea id="prop-lock" className="script-input compact-textarea" value=${asText(storyboard.continuity_bible?.props)} onChange=${event => updateBible('props', event.target.value.split('\n').filter(Boolean))} />
        </div>
        <div className="storyboard-list">${storyboard.scenes.map((scene, index) => html`<article className="storyboard-card" key=${scene.scene_number || index}>
          <div className="storyboard-card-head"><span className="scene-chip">SCENE ${String(index + 1).padStart(2, '0')}</span><span className="scene-length">${scene.duration || 6}s shot</span><button type="button" className="scene-remove" aria-label=${`Remove scene ${index + 1}`} onClick=${() => setStoryboard(current => ({...current, scenes: current.scenes.filter((_, sceneIndex) => sceneIndex !== index)}))}>Remove</button></div>
          <label className="input-label" htmlFor=${`scene-duration-${index}`}>Shot duration (seconds)</label><input id=${`scene-duration-${index}`} className="text-input short-input" type="number" min="2" max="10" step="1" value=${scene.duration || 6} onChange=${event => updateScene(index, 'duration', Math.max(2, Math.min(10, Number(event.target.value) || 5)))} />
          <label className="input-label" htmlFor=${`scene-visual-${index}`}>What happens on screen</label><textarea id=${`scene-visual-${index}`} className="script-input" value=${scene.visual || ''} onChange=${event => updateScene(index, 'visual', event.target.value)} />
          ${scene.render_plan && html`<div className="scene-render-plan"><p className="input-label">Python render guide · generated from the script</p><div className="storyboard-two-col"><div><label className="input-label" htmlFor=${`scene-subject-${index}`}>Visual subject</label><select id=${`scene-subject-${index}`} className="select-input" value=${scene.render_plan.subject || 'unknown'} onChange=${event => updateRenderPlan(index, 'subject', event.target.value)}>${['people','camera','car','food','building','nature','chart','object','unknown'].map(value => html`<option value=${value}>${value}</option>`)}</select></div><div><label className="input-label" htmlFor=${`scene-environment-${index}`}>Setting type</label><select id=${`scene-environment-${index}`} className="select-input" value=${scene.render_plan.environment || 'unknown'} onChange=${event => updateRenderPlan(index, 'environment', event.target.value)}>${['interior','urban','courtyard','castle','church','nature','coast','space','studio','road','kitchen','laboratory','unknown'].map(value => html`<option value=${value}>${value}</option>`)}</select></div><div><label className="input-label" htmlFor=${`scene-action-${index}`}>Main action</label><select id=${`scene-action-${index}`} className="select-input" value=${scene.render_plan.action || 'unknown'} onChange=${event => updateRenderPlan(index, 'action', event.target.value)}>${['stand','walk','run','enter','exit','gather','drive','fight','reach','lift','throw','assemble','gesture','observe','talk','demonstrate','unknown'].map(value => html`<option value=${value}>${value}</option>`)}</select></div><div><label className="input-label" htmlFor=${`scene-camera-move-${index}`}>Camera movement</label><select id=${`scene-camera-move-${index}`} className="select-input" value=${scene.render_plan.camera_move || 'static'} onChange=${event => updateRenderPlan(index, 'camera_move', event.target.value)}>${['push_in','pan_left','pan_right','track','orbit','static'].map(value => html`<option value=${value}>${value.replaceAll('_',' ')}</option>`)}</select></div></div></div>`}
          <details className="scene-code"><summary>Scene drawing program · ${scene.scene_code_source === 'free_text_model' && scene.python_scene_code ? 'LLM code validated' : 'Hosted API scene art unavailable'}</summary><p>The hosted text API must return validated drawing calls for every scene. The renderer uses each shot’s actual cast, props, positions, colors, layering, and motion when code is available. If all configured text APIs fail, rendering stops with a provider error.</p><pre>${scene.python_scene_code || 'No validated scene code. Retry when the hosted text API is available.'}</pre></details>
          <div className="storyboard-two-col"><div><label className="input-label" htmlFor=${`scene-camera-${index}`}>Camera</label><input id=${`scene-camera-${index}`} className="text-input" value=${scene.camera || ''} onChange=${event => updateScene(index, 'camera', event.target.value)} /></div><div><label className="input-label" htmlFor=${`scene-dialogue-${index}`}>Spoken dialogue</label><textarea id=${`scene-dialogue-${index}`} className="script-input compact-textarea" value=${scene.dialogue || ''} onChange=${event => updateScene(index, 'dialogue', event.target.value)} /></div></div>
          <label className="input-label" htmlFor=${`scene-narration-${index}`}>Voiceover narration</label><textarea id=${`scene-narration-${index}`} className="script-input compact-textarea" value=${scene.narration || ''} onChange=${event => updateScene(index, 'narration', event.target.value)} />
          <div className="storyboard-two-col"><div><label className="input-label" htmlFor=${`scene-cast-${index}`}>Characters in frame</label><textarea id=${`scene-cast-${index}`} className="script-input compact-textarea" value=${asText(scene.characters)} onChange=${event => updateScene(index, 'characters', event.target.value.split('\n').filter(Boolean))} /></div><div><label className="input-label" htmlFor=${`scene-props-${index}`}>Props and their state</label><textarea id=${`scene-props-${index}`} className="script-input compact-textarea" value=${asText(scene.props)} onChange=${event => updateScene(index, 'props', event.target.value.split('\n').filter(Boolean))} /></div></div>
          <label className="input-label" htmlFor=${`scene-continuity-${index}`}>Continuity into this shot</label><textarea id=${`scene-continuity-${index}`} className="script-input compact-textarea" value=${scene.continuity_from_previous || ''} onChange=${event => updateScene(index, 'continuity_from_previous', event.target.value)} />
          <label className="input-label" htmlFor=${`scene-out-${index}`}>State to carry into next shot</label><input id=${`scene-out-${index}`} className="text-input" value=${scene.continuity_after || ''} onChange=${event => updateScene(index, 'continuity_after', event.target.value)} />
        </article>`)}</div>
        <button type="button" className="outline-button add-scene-button" onClick=${() => setStoryboard(current => ({...current, scenes: [...current.scenes, {scene_number: current.scenes.length + 1, duration: 5, visual: '', camera: '', characters: [], props: [], dialogue: '', narration: '', continuity_from_previous: '', continuity_after: '', status: 'planned'}]}))}>＋ Add scene</button>
        <details className="generated-script"><summary>Read the full spoken script · ${storyboard.model || 'Groq / OpenRouter hosted text API'}</summary><p>${storyboard.full_script}</p></details>
      </div>`}
      ${form.step === 3 && html`<div className="flow-step-content">
        <div className="flow-title-block"><p className="flow-kicker">STEP 3 · VIDEO FORMAT</p><h2 id="flow-title">Choose your video dimensions.</h2><p>Every approved scene is rendered as a connected shot, then assembled into one video.</p></div>
        <div className="format-grid"><button type="button" className=${`format-card ${form.format === 'shorts' ? 'selected' : ''}`} onClick=${() => patchForm({format: 'shorts'})}><div className="format-card-head"><div><b>YouTube Shorts</b><p>Vertical · phone-first</p></div><span className="radio-dot"></span></div><div className="aspect-wrap"><div className="aspect vertical"></div></div><div className="format-details"><b>9:16 portrait</b><span>720p render, upscaled on export</span></div></button>
          <button type="button" className=${`format-card ${form.format === 'long' ? 'selected' : ''}`} onClick=${() => patchForm({format: 'long'})}><div className="format-card-head"><div><b>Long-form video</b><p>Landscape · standard YouTube</p></div><span className="radio-dot"></span></div><div className="aspect-wrap"><div className="aspect horizontal"></div></div><div className="format-details"><b>16:9 landscape</b><span>720p render, upscaled on export</span></div></button></div>
        <div className="details-grid"><div><label className="input-label" htmlFor="quality-select">Export resolution</label><select id="quality-select" className="select-input" value=${form.resolution} onChange=${event => patchForm({resolution: event.target.value})}><option value="720p">720p · HD</option><option value="1080p">1080p · upscaled export</option></select><p className="field-hint">Cartoon scenes are drawn at a lower working resolution, then upscaled to the chosen export size.</p></div></div>
      </div>`}
      ${form.step === 4 && storyboard && html`<div className="flow-step-content">
        <div className="flow-title-block"><p className="flow-kicker">STEP 4 · READY TO CREATE</p><h2 id="flow-title">Review your production.</h2><p>CreatorAI renders the approved scene drawing programs as animated cartoons with Python and FFmpeg, then assembles them into an MP4.</p></div>
        <div className="review-card"><div className="review-line"><span>Story</span><b>${storyboard.title}</b></div><div className="review-line"><span>Niche</span><b>${form.niche}</b></div><div className="review-line"><span>Scenes</span><b>${storyboard.scenes.length} connected shots</b></div><div className="review-line"><span>Frame</span><b>${form.format === 'shorts' ? '9:16 portrait' : '16:9 landscape'} · ${form.resolution}</b></div><div className="review-line"><span>Art style</span><b>2D vector cartoons</b></div><div className="review-line"><span>Continuity</span><b>Consistent character and prop designs</b></div></div>
        <div className="review-note"><b>How it is drawn</b> Groq creates safe vector-style drawing instructions for each scene. CreatorAI renders and animates them locally with Python, then assembles the MP4 with FFmpeg.</div>
      </div>`}
      ${error && html`<div className="job-error"><b>Could not continue</b><p>${error}</p></div>`}
      ${form.loading && html`<div className="storyboard-loading" role="status"><span className="loading-orbit"></span><b>Building your scene plan</b><p>Preserving the story, then mapping cast, props, camera, and shot-to-shot continuity.</p></div>`}
    </div>
    <div className="flow-footer"><button className="quiet-button" disabled=${form.step === 1 || form.loading || form.busy} onClick=${previousStep}>← Back</button><span className="save-note"><span>●</span> Review every shot before rendering</span>
      ${form.step === 1 && html`<button className="primary-button" disabled=${form.loading || (!form.topic.trim() && form.source === 'generate') || (!form.script.trim() && form.source === 'script')} onClick=${createStoryboard}>${form.loading ? 'Planning…' : 'Create storyboard →'}</button>`}
      ${form.step === 2 && html`<button className="primary-button" disabled=${form.loading || !storyboard?.scenes?.length} onClick=${() => patchForm({step: 3})}>Continue to format →</button>`}
      ${form.step === 3 && html`<button className="primary-button" onClick=${nextFromFormat}>Review production →</button>`}
      ${form.step === 4 && html`<button className="primary-button" disabled=${form.busy} onClick=${startProduction}>${form.busy ? 'Starting…' : 'Generate video with free fallback →'}</button>`}
    </div>
  </section>`, modalHost, 'production-flow'));

  if (jobHost) portal.push(createPortal(html`<${JobPanel} job=${job} onRetry=${() => openFlow(job)} />`, jobHost, 'studio-job'));
  if (cinematicJobHost) portal.push(createPortal(html`<${JobPanel} job=${job} onRetry=${() => openFlow(job)} />`, cinematicJobHost, 'cinematic-job'));
  if (cpuPipelineHost) portal.push(createPortal(html`<${CpuPipelinePanel} />`, cpuPipelineHost, 'cpu-pipeline'));
  if (toastHost) portal.push(createPortal(html`<span>${toast}</span>`, toastHost, 'toast'));
  return html`<div className="react-runtime" aria-hidden="true">${portal}</div>`;
}

function CpuPipelinePanel() {
  const [title, setTitle] = useState('A little adventure');
  const [script, setScript] = useState('A curious little hero finds a glowing star.\nThe star lights up a quiet path home.\nSmall discoveries can change the whole day.');
  const [style, setStyle] = useState('anime-lite');
  const [format, setFormat] = useState('shorts');
  const [job, setJob] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!job?.id || ['completed', 'failed'].includes(job.status)) return undefined;
    let cancelled = false;
    let timer;
    const poll = async () => {
      try {
        const response = await fetch(`/api/cpu-pipeline/jobs/${encodeURIComponent(job.id)}`);
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || 'Could not refresh render status.');
        if (cancelled) return;
        setJob(result);
        if (!['completed', 'failed'].includes(result.status)) timer = window.setTimeout(poll, 1500);
      } catch (err) {
        if (!cancelled) { setError(err.message); timer = window.setTimeout(poll, 4000); }
      }
    };
    timer = window.setTimeout(poll, 1000);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [job?.id, job?.status]);

  const start = async event => {
    event.preventDefault();
    setError('');
    setJob(null);
    setBusy(true);
    try {
      const response = await fetch('/api/cpu-pipeline/jobs', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({title, script, style, format}),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(result.detail || 'Could not start the CPU render.');
      setJob(result);
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  };

  const lines = script.split('\n').filter(line => line.trim()).length;
  return html`<div className="animation-layout">
    <form className="animation-form" onSubmit=${start}>
      <label className="input-label" htmlFor="animation-title">Project title</label>
      <input id="animation-title" className="text-input" maxLength="100" value=${title} onInput=${event => setTitle(event.currentTarget.value)} required />
      <label className="input-label" htmlFor="animation-scenes">Scene narration <span className="animation-hint">one scene per line · 1–8 scenes</span></label>
      <textarea id="animation-scenes" className="script-input animation-script" maxLength="5000" value=${script} onInput=${event => setScript(event.currentTarget.value)} required></textarea>
      <div className="animation-options">
        <label className="input-label">Visual style<select className="select-input" value=${style} onChange=${event => setStyle(event.currentTarget.value)}><option value="anime-lite">Anime-lite</option><option value="cartoon">Bright cartoon</option><option value="pixel-art">Pixel-inspired palette</option></select></label>
        <label className="input-label">Video format<select className="select-input" value=${format} onChange=${event => setFormat(event.currentTarget.value)}><option value="shorts">Shorts · 9:16</option><option value="long">Landscape · 16:9</option></select></label>
      </div>
      <button className="primary-button animation-submit" disabled=${busy || !title.trim() || !script.trim() || lines > 8}>${busy ? 'Starting render…' : 'Render CPU cartoon →'}</button>
      <p className="animation-smallprint">Narration and story-aware scene art use your configured hosted API keys. Pillow and FFmpeg render the video locally.</p>
    </form>
    <section className="animation-output" aria-live="polite">
      ${!job && html`<div className="animation-empty"><span>◉</span><h2>Your render appears here</h2><p>Each narration line is sent to the configured text model for a scene-specific drawing program. Named characters recur only when the story calls for them; artifact and setting shots can have no person.</p></div>`}
      ${job && html`<div className="animation-result"><div className="animation-result-head"><div><p className="flow-kicker">${job.status === 'completed' ? 'RENDER COMPLETE' : job.status === 'failed' ? 'RENDER FAILED' : 'CPU PIPELINE'}</p><h2>${job.title}</h2></div><span className=${`job-status ${job.status === 'completed' ? 'success' : job.status === 'failed' ? 'failure' : ''}`}>${job.status === 'completed' ? 'READY' : job.status === 'failed' ? 'FAILED' : `${job.progress || 0}%`}</span></div>
      ${!['completed', 'failed'].includes(job.status) && html`<div className="job-progress"><div className="progress-track"><span style=${{width: `${Math.max(5, job.progress || 5)}%`}}></span></div><div className="progress-label"><b>${job.stage}</b><span>${job.progress || 0}%</span></div></div>`}
      ${job.status === 'completed' && html`<video className="generated-video" controls playsInline src=${job.video_url}></video><div className="video-download-row"><a className="primary-button download-button" href=${`${job.video_url}?download=1`}><span>↓</span> Download MP4</a><span>${format === 'shorts' ? '9:16' : '16:9'} · CPU render</span></div>`}
      ${job.status === 'failed' && html`<div className="job-error"><b>Could not render this video</b><p>${job.error}</p></div>`}
      <p className="model-credit">${job.status === 'completed' ? 'Narration and scene art used hosted APIs; Pillow and FFmpeg rendered the video locally.' : 'Hosted API narration and scene art are required; video encoding runs locally.'}</p></div>`}
      ${error && html`<p className="job-warning">${error}</p>`}
    </section>
  </div>`;
}

function JobPanel({job, onRetry}) {
  if (!job) return null;
  const failed = job.status === 'failed';
  const complete = job.status === 'completed';
  const percent = Number(job.progress || 0);
  return html`<div className="job-panel-content">
    <div className="job-header"><div><p className="flow-kicker">${complete ? 'YOUR VIDEO IS READY' : failed ? 'GENERATION NEEDS ATTENTION' : 'CREATORAI IS WORKING'}</p><h2>${job.title || job.topic || 'Preparing your video'}</h2></div><span className=${`job-status ${complete ? 'success' : failed ? 'failure' : ''}`}>${complete ? 'READY' : failed ? 'FAILED' : `${percent}%`}</span></div>
    ${!complete && !failed && html`<div className="job-progress"><div className="progress-track"><span style=${{width: `${Math.max(5, percent)}%`}}></span></div><div className="progress-label"><b>${job.stage}</b><span>${percent}%</span></div></div>`}
    ${job.generated_script && html`<details className="generated-script"><summary>Read the spoken script · ${job.text_model || job.model || 'hosted text API'}</summary><p>${job.generated_script}</p></details>`}
    ${complete && html`<div className="generated-cut"><video className="generated-video" controls playsInline src=${job.video_url}></video><div className="video-download-row"><a className="primary-button download-button" href=${job.download_url}><span>↓</span> Download MP4</a><span>MP4 · ${job.aspect_ratio} · ${job.resolution}</span></div><p className="model-credit">Scene-specific visuals were authored by the hosted text API and animated with Python/FFmpeg.</p>${job.credits_url && html`<div className="footage-credits"><b>Image licensing</b><a href=${job.credits_url}>Download image credits ↗</a></div>`}</div>`}
    ${complete && html`<details className="scene-previews"><summary>Review ${job.scenes?.length || 0} generated scene clips</summary><div className="scene-preview-list">${(job.scenes || []).map((scene, index) => html`<article className="scene-preview" key=${index}><div><b>Scene ${String(index + 1).padStart(2, '0')}</b><span>${scene.video_model || job.video_model}</span></div>${scene.clip_url && html`<video controls playsInline preload="metadata" src=${scene.clip_url}></video>`}<p>${scene.visual}</p>${scene.image_page_url && html`<p><a href=${scene.image_page_url} target="_blank" rel="noreferrer">${scene.image_credit || 'Image source and license'} ↗</a></p>`}</article>`)}</div></details>`}
    ${job.warning && html`<p className="job-warning">${job.warning}</p>`}
    ${job.poll_error && html`<p className="job-warning">Status refresh paused: ${job.poll_error}</p>`}
    ${failed && html`<div className="job-error"><b>Video generation stopped</b><p>${job.error || 'The job could not finish.'}</p><p>CreatorAI uses the selected text model’s validated drawing programs to render cartoon scenes locally with Python and FFmpeg.</p><button className="outline-button" onClick=${onRetry}>Retry video generation</button></div>`}
    ${!complete && !failed && html`<p className="job-warning">Local model-authored drawing instructions are being rendered frame by frame as cartoon scenes, then assembled locally with Python and FFmpeg.</p>`}
  </div>`;
}

function asText(value) {
  if (Array.isArray(value)) return value.map(item => typeof item === 'string' ? item : JSON.stringify(item)).join('\n');
  return typeof value === 'string' ? value : '';
}

createRoot(document.querySelector('#react-root')).render(html`<${HashRouter}><${Routes}><${Route} path="*" element=${React.createElement(App)} /></${Routes}></${HashRouter}>`);
