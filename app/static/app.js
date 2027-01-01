const $ = (selector, parent = document) => parent.querySelector(selector);
const tg = window.Telegram?.WebApp;
const paths = {
  shop: '<path d="M4 9v11h16V9M3 9l2-6h14l2 6M3 9c0 3 4 3 4 0 0 3 5 3 5 0 0 3 5 3 5 0 0 3 4 3 4 0M9 20v-7h6v7"/>',
  bag: '<path d="M5 7h14l2 14H3L5 7Z"/><path d="M8 8V6a4 4 0 0 1 8 0v2"/>',
  user: '<circle cx="12" cy="7" r="4"/><path d="M4 21v-2a8 8 0 0 1 16 0v2"/>',
  support: '<path d="M3 13v-2a9 9 0 0 1 18 0v6a4 4 0 0 1-4 4h-5M3 12h4v6H3v-6ZM17 12h4v6h-4v-6Z"/>',
  search: '<circle cx="10" cy="10" r="7"/><path d="m15 15 6 6"/>',
  filter: '<path d="M3 6h18M3 12h18M3 18h18"/><circle cx="8" cy="6" r="2" fill="currentColor"/><circle cx="16" cy="12" r="2" fill="currentColor"/><circle cx="10" cy="18" r="2" fill="currentColor"/>',
  shield: '<path d="m12 2 8 3v6c0 5-8 11-8 11S4 16 4 11V5l8-3Z"/><path d="m8 11 3 3 5-5"/>',
  menu: '<path d="M4 7h16M4 12h11M4 17h16"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7h.01"/>',
  spark: '<path d="m12 2 2.5 7.5L22 12l-7.5 2.5L12 22l-2.5-7.5L2 12l7.5-2.5L12 2Z"/>',
};
const icon = name => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${paths[name] || paths.info}</svg>`;
// Values originate from the user's installed Mono pack, observed in Telegram.
const premiumRoles = {shop:'5362005440555165523',bag:'5364271293501844416',user:'5361924531961247694',support:'5361755297364882112',search:'5361797731641764545',shield:'5362071638886104603'};
const state = {screen:'catalog', config:{}, profile:null, authError:null, items:[], query:'', category:'all', country:'all', sort:'new', filters:false, purchasesTab:'active', loading:false};
let emojiManifest = {}, emojiCleanup = [], toastTimer;
const content = $('#content');
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const storedMotion = () => {try{return localStorage.getItem('harledy-reduce-motion') === '1';}catch{return false;}};
const reduceMotion = () => storedMotion() || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
function applyMotion(){document.documentElement.classList.toggle('reduce-motion',reduceMotion());$('#motion-toggle').checked=storedMotion();}
applyMotion();
function safeInsets(){
  const root=document.documentElement.style;
  root.setProperty('--top-safe',`${Math.max(tg?.safeAreaInset?.top||0,tg?.contentSafeAreaInset?.top||0)}px`);
  root.setProperty('--bottom-safe',`${Math.max(tg?.safeAreaInset?.bottom||0,tg?.contentSafeAreaInset?.bottom||0)}px`);
}
function setupTelegram(){
  if(!tg) return;
  try{tg.ready();tg.expand();tg.setHeaderColor('#071524');tg.setBackgroundColor('#071524');
    if(tg.isVersionAtLeast?.('7.10')) tg.setBottomBarColor('#071524');
    tg.onEvent('safeAreaChanged',safeInsets);tg.onEvent('contentSafeAreaChanged',safeInsets);
    tg.onEvent('themeChanged',safeInsets);
    tg.BackButton.onClick(()=>navigate('catalog'));
  }catch{} safeInsets();
}
setupTelegram();
function footer(){return '<footer class="footer"><img src="./assets/avatar.webp" alt="">Harledy Shop</footer>';}
function hero(name,alt){return `<div class="hero"><img src="./assets/${name}.webp" alt="${alt}" width="1536" height="739" decoding="async"></div>`;}
function toast(text){clearTimeout(toastTimer);$('#toast').textContent=text;$('#toast').hidden=false;toastTimer=setTimeout(()=>$('#toast').hidden=true,4000);}
function openBot(payload=''){
  if(!state.config.bot_username){toast('Ссылка на бота ещё не настроена.');return;}
  const url=`https://t.me/${state.config.bot_username}${payload?`?start=${encodeURIComponent(payload)}`:''}`;
  if(tg?.initData)tg.openTelegramLink(url);else window.open(url,'_blank','noopener,noreferrer');
}
function catalog(){
 return `${hero('catalog','Каталог Harledy Shop')}
 <section class="finder" aria-label="Подбор аккаунта">
 <div class="page-title"><h1>Найти аккаунт</h1><span class="stock">${state.items.length} в наличии</span></div>
 <div class="search-row"><div class="search-wrap">${icon('search')}<input type="search" id="search" placeholder="Страна или номер" aria-label="Поиск по каталогу" value="${escapeHTML(state.query)}" autocomplete="off"></div>
 <button class="text-button" id="filters-toggle" aria-label="Фильтры" title="Фильтры" aria-expanded="${state.filters}" aria-controls="filters">${icon('filter')}</button></div>
 <div class="chips" role="group" aria-label="Категории">${[['all','Все'],['premium','Premium'],['aged','Старше года'],['fresh','Свежие']].map(([id,label])=>`<button class="chip" data-category="${id}" aria-pressed="${state.category===id}">${label}</button>`).join('')}</div>

 <div id="filters" class="filters" ${state.filters?'':'hidden'}><label>Страна<select id="country"><option value="all">Все страны</option>${[...new Set(state.items.map(a=>a.country))].sort().map(c=>`<option ${state.country===c?'selected':''} value="${escapeHTML(c)}">${escapeHTML(c)}</option>`).join('')}</select></label><label>Сортировка<select id="sort"><option value="new" ${state.sort==='new'?'selected':''}>Сначала новые</option><option value="old" ${state.sort==='old'?'selected':''}>Сначала старые</option></select></label></div>
 <p class="metadata" id="results-label" role="status" hidden></p></section><div id="catalog-results" aria-live="polite"></div><div class="note">${icon('shield')}<p>Гарантия действует до первого входа в аккаунт. После входа ответственность за аккаунт несёт покупатель.</p></div>
 <section class="section"><div class="quick-links"><button class="quick-link" data-screen="guide">${icon('info')}Как пользоваться</button><button class="quick-link" data-screen="support">${icon('support')}Поддержка</button></div></section>${footer()}`;
}
function renderResults(){
 let items=state.items.filter(a=>(state.country==='all'||a.country===state.country)&&(state.category==='all'||a.category===state.category)&&`${a.country} ${a.id}`.toLowerCase().includes(state.query.toLowerCase()));
 items.sort((a,b)=>state.sort==='old'?a.id-b.id:b.id-a.id);
 const label = $('#results-label');
 label.hidden = !(state.query || state.category !== 'all' || state.country !== 'all');
 label.textContent = label.hidden ? '' : `Найдено: ${items.length}`;
 const results=$('#catalog-results');results.replaceChildren();
 if(!items.length){results.innerHTML=`<div class="empty"><span class="empty-icon">${icon('bag')}</span><h2>${state.items.length?'Ничего не найдено':'Пока нет аккаунтов'}</h2><p>${state.items.length?'Попробуйте другую страну или сбросьте фильтры.':'Уточнить наличие можно в поддержке.'}</p>${state.items.length?'<button class="button secondary" id="reset-filters">Сбросить фильтры</button>':'<button class="button secondary" data-screen="support">Написать в поддержку</button>'}</div>`;return;}
 for(const a of items){const el=document.createElement('article');el.className='account-card';el.innerHTML=`<div class="account-heading"><h2>${escapeHTML(a.country)}</h2><span class="status-label">№${Number(a.id)}</span></div><p class="metadata">${escapeHTML(a.description||'')}</p><button class="button" data-account="${Number(a.id)}">Открыть в боте</button>`;results.append(el);}
}
function authCard(){return `<div class="empty"><span class="empty-icon">${icon('user')}</span><h2>${state.authError?'Не удалось загрузить профиль':'Откройте магазин в Telegram'}</h2><p>${state.authError?'Обновите данные. Если срок входа истёк, закройте мини-апп и откройте снова из бота.':'Покупки и профиль доступны при запуске мини-аппа из вашего бота.'}</p><button class="button" id="${state.authError?'refresh-profile':'open-bot'}">${state.authError?'Повторить':'Открыть бота'}</button></div>`;}
function purchases(){
 const rows=state.profile?.accounts||[];
 const active=rows.filter(a=>!a.ended),ended=rows.filter(a=>a.ended);
 return `<div class="page-title"><h1>Мои покупки</h1></div>${!state.profile?authCard():`<div class="chips" role="group" aria-label="Статус покупок"><button class="chip" data-purchases-tab="active" aria-pressed="${state.purchasesTab==='active'}">Активные · ${active.length}</button><button class="chip" data-purchases-tab="ended" aria-pressed="${state.purchasesTab==='ended'}">Завершённые · ${ended.length}</button></div><section class="section">${(state.purchasesTab==='active'?active:ended).map(a=>`<article class="account-card"><div class="account-heading"><h2>${escapeHTML(a.country||'Аккаунт')}</h2><span class="status-label">№${Number(a.id)}</span></div><p class="metadata">${a.ended?'Сессия бота завершена':'Карточка и действия доступны в боте'}</p><button class="button secondary" data-account="${Number(a.id)}">Открыть карточку в боте</button></article>`).join('')||`<div class="empty"><span class="empty-icon">${icon('bag')}</span><h2>${state.purchasesTab==='active'?'Здесь будут ваши покупки':'Нет завершённых сессий'}</h2><p>${state.purchasesTab==='active'?'После выдачи аккаунт появится в этом разделе.':'Аккаунты с завершённой сессией бота появятся здесь.'}</p><button class="button secondary" data-screen="catalog">Перейти в каталог</button></div>`}</section>`}<section class="section"><details class="faq"><summary>Где получить данные аккаунта?</summary><p>Нажмите «Открыть карточку в боте». Там находятся данные и доступные действия с аккаунтом.</p></details><details class="faq"><summary>До какого момента действует гарантия?</summary><p>До первого входа в аккаунт. После входа вся ответственность за аккаунт переходит покупателю.</p></details></section>${footer()}`;
}
function profile(){
 const name=state.profile?.user?.first_name||'Ваш профиль';
 return `<div class="profile-head"><img src="./assets/avatar.webp" alt="Аля — Harledy Shop" width="76" height="76"><div><h1>${escapeHTML(name)}</h1><p class="metadata">${state.profile?.user?.username?`@${escapeHTML(state.profile.user.username)}`:'Harledy Shop'}</p></div></div>${!state.profile?authCard():`<div class="account-card"><h2>Мои покупки</h2><p class="support-copy">Аккаунтов: ${state.profile.accounts.length}</p><button class="button secondary" data-screen="purchases">Открыть покупки</button></div>`}<div class="profile-list"><button class="menu-row" data-screen="guide">Как пользоваться магазином</button><button class="menu-row" data-screen="support">Поддержка</button><label class="motion-row">Уменьшить анимации<input id="profile-motion" type="checkbox" role="switch" ${storedMotion()?'checked':''}></label><button class="menu-row" id="replay-splash">Посмотреть экран загрузки</button></div>${footer()}`;
}
function support(){return `${hero('support','Поддержка Harledy Shop')}<h1 class="support-heading">Поможем разобраться</h1><p class="support-copy">Укажите номер аккаунта и опишите, что произошло. Если есть ошибка — приложите скриншот.</p><button class="button" id="contact-support">${icon('support')}Написать в поддержку</button><section class="section"><h2>Частые вопросы</h2><details class="faq"><summary>Где посмотреть мои покупки?</summary><p>Откройте вкладку «Мои». Войдите через Telegram, чтобы увидеть свои аккаунты.</p></details><details class="faq"><summary>Что делать, если не получается войти?</summary><p>Откройте карточку в боте, проверьте номер аккаунта и обратитесь в поддержку. Не отправляйте пароль 2FA или строку сессии в обращении.</p></details><details class="faq"><summary>Как действует гарантия?</summary><p>Гарантия действует до первого входа в аккаунт. После входа ответственность за аккаунт несёт покупатель.</p></details></section>${footer()}`;}
function guide(){return `${hero('welcome','Harledy Shop')}<div class="page-title"><h1>Как пользоваться</h1></div><section class="guide-step"><h2>Выберите аккаунт</h2><p>Откройте каталог. Для поиска используйте страну и категории.</p></section><section class="guide-step"><h2>Откройте свои покупки</h2><p>Выданные аккаунты появятся во вкладке «Мои». Личные данные доступны только владельцу покупки.</p></section><section class="guide-step"><h2>Перейдите в бота</h2><p>Кнопка в карточке откроет ваш аккаунт в боте с доступными действиями.</p></section><section class="guide-step"><h2>Проверьте условия</h2><p>Гарантия действует до первого входа в аккаунт. После входа ответственность переходит покупателю.</p></section><div class="section"><button class="button" data-screen="catalog">Открыть каталог</button></div>${footer()}`;}
function render(enter = false){
 emojiCleanup.forEach(stop=>stop());emojiCleanup=[];
 content.classList.remove('screen-enter');
 content.innerHTML=({catalog,purchases,profile,support,guide}[state.screen]||catalog)();
 if(state.screen==='catalog')renderResults();
 const dock = $('.bottom-nav');
 const tabs = Array.from(dock.querySelectorAll('button'));
 const selected = tabs.findIndex(tab => tab.dataset.screen === state.screen);
 dock.classList.toggle('has-selection', selected >= 0);
 if (selected >= 0) dock.style.setProperty('--tab', selected);
 tabs.forEach((tab, index) => {
   if (index === selected) tab.setAttribute('aria-current', 'page');
   else tab.removeAttribute('aria-current');
 });
 document.querySelectorAll('[data-icon]').forEach(el=>el.innerHTML=`<span class="premium-icon" data-role="${el.dataset.icon}">${icon(el.dataset.icon)}</span>`);
 if (enter && !reduceMotion()) content.classList.add('screen-enter');
 if(tg?.BackButton){try{state.screen==='catalog'?tg.BackButton.hide():tg.BackButton.show();}catch{}}
 mountPremium();
}
function navigate(screen){const changed = state.screen !== screen;state.screen=screen;$('#menu-dialog').close();$('#menu-button').setAttribute('aria-expanded','false');render(changed);window.scrollTo({top:0,behavior:'instant'});content.focus({preventScroll:true});if(tg?.initData){try{tg.HapticFeedback?.selectionChanged();}catch{}}}
async function requestJSON(path, options={}){const response=await fetch(path,{...options,signal:AbortSignal.timeout(10000)});if(!response.ok)throw new Error(`HTTP ${response.status}`);return response.json();}
async function refreshProfile(){
 if(!tg?.initData){state.profile=null;return;}
 state.authError=null;
 try{state.profile=await requestJSON('./api/profile',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({init_data:tg.initData})});}catch{state.profile=null;state.authError=true;}
}
async function boot(){
 const splash=$('#splash'),progress=$('#load-progress');splash.classList.remove('done');$('#app').inert=true;$('#load-retry').hidden=true;$('#load-label').textContent='Открываем магазин';progress.style.width='0%';
 let done=0;const mark=()=>progress.style.width=`${++done/3*100}%`;
 try{
  await Promise.all([
    requestJSON('./api/config').then(config=>{state.config=config;mark();}),
    new Promise((resolve,reject)=>{const img=new Image();const timer=setTimeout(()=>reject(new Error('image timeout')),10000);img.onload=()=>{clearTimeout(timer);mark();resolve();};img.onerror=()=>{clearTimeout(timer);reject(new Error('image error'));};img.src='./assets/avatar.webp';}),
    requestJSON('./api/catalog').then(data=>{state.items=data.items||[];mark();})
  ]);
  render(true);$('#app').inert=false;splash.classList.add('done');
  await refreshProfile();if(['profile','purchases'].includes(state.screen))render();
  refreshEmoji();
 }catch{ $('#load-label').textContent='Не удалось загрузить магазин';$('#load-retry').hidden=false; }
}
function refreshEmoji(attempt=0){
 requestJSON('./api/emoji').then(manifest=>{
  emojiManifest=manifest;mountPremium();
  if(Object.keys(manifest).length<6&&attempt<5)setTimeout(()=>refreshEmoji(attempt+1),2000);
 }).catch(()=>{});
}
function mountPremium(){
 if(!Object.keys(emojiManifest).length)return;
 document.querySelectorAll('.premium-icon[data-role]').forEach(slot=>{
 const role=slot.dataset.role,resource=emojiManifest[premiumRoles[role]];
 if(!resource||slot.dataset.mounted===resource.url)return;
 slot.dataset.mounted=resource.url;
 slot.classList.toggle('repaint',Boolean(resource.needs_repainting));
 if(resource.format==='webp'){const image=new Image(24,24);image.alt='';image.onload=()=>slot.replaceChildren(image);image.src=resource.url;}
 else if(resource.format==='webm'){
  const video=document.createElement('video');video.muted=true;video.playsInline=true;video.loop=true;video.src=resource.url;video.setAttribute('aria-hidden','true');
  const update=()=>{if(document.hidden||reduceMotion()){video.pause();}else video.play().catch(()=>{});};video.addEventListener('loadeddata',()=>{slot.replaceChildren(video);update();});document.addEventListener('visibilitychange',update);emojiCleanup.push(()=>{video.pause();document.removeEventListener('visibilitychange',update);});
 }else if(resource.format==='json'&&window.lottie){
  const backup=slot.innerHTML;slot.replaceChildren();const anim=window.lottie.loadAnimation({container:slot,renderer:'svg',loop:!reduceMotion(),autoplay:!reduceMotion(),path:resource.url});anim.addEventListener('data_failed',()=>slot.innerHTML=backup);
  const update=()=>document.hidden||reduceMotion()?anim.pause():anim.play();document.addEventListener('visibilitychange',update);emojiCleanup.push(()=>{anim.destroy();document.removeEventListener('visibilitychange',update);delete slot.dataset.mounted;});
 }
 });
}
document.addEventListener('click',async event=>{
 const button=event.target.closest('button');if(!button)return;
 if(button.dataset.screen){navigate(button.dataset.screen);return;}
 if (button.dataset.category) {
   state.category = button.dataset.category;
   button.parentElement.querySelectorAll('[data-category]').forEach(chip =>
     chip.setAttribute('aria-pressed', String(chip === button)));
   renderResults();
   return;
 }
 if(button.dataset.purchasesTab){state.purchasesTab=button.dataset.purchasesTab;render();return;}
 if(button.dataset.account){openBot(`acc_${button.dataset.account}`);return;}
 if(button.id==='menu-button'){$('#menu-dialog').showModal();button.setAttribute('aria-expanded','true');}
 if(button.classList.contains('close-dialog')){$('#menu-dialog').close();$('#menu-button').setAttribute('aria-expanded','false');}
 if(button.id==='filters-toggle'){state.filters=!state.filters;$('#filters').hidden=!state.filters;button.setAttribute('aria-expanded',String(state.filters));}
 if(button.id==='reset-filters'){Object.assign(state,{query:'',category:'all',country:'all'});render();}
 if(button.id==='open-bot')openBot();
 if(button.id==='contact-support'){const username=state.config.support_username||state.config.bot_username;if(!username){toast('Контакт поддержки ещё не настроен.');return;}const url=`https://t.me/${username}`;if(tg?.initData)tg.openTelegramLink(url);else window.open(url,'_blank','noopener,noreferrer');}
 if(button.id==='refresh-profile'){button.disabled=true;await refreshProfile();render();}
 if(button.id==='load-retry')boot();
 if(button.id==='replay-splash')boot();
});
document.addEventListener('input',event=>{if(event.target.id==='search'){state.query=event.target.value;renderResults();}});
document.addEventListener('change',event=>{
 if(event.target.id==='country'){state.country=event.target.value;renderResults();}
 if(event.target.id==='sort'){state.sort=event.target.value;renderResults();}
 if(['motion-toggle','profile-motion'].includes(event.target.id)){try{localStorage.setItem('harledy-reduce-motion',event.target.checked?'1':'0');}catch{}applyMotion();render();}
});
$('#menu-dialog').addEventListener('close',()=>$('#menu-button').setAttribute('aria-expanded','false'));
window.matchMedia('(prefers-reduced-motion: reduce)').addEventListener('change',()=>{applyMotion();render();});
$('#menu-button').innerHTML=icon('menu');
const lottieScript=document.createElement('script');lottieScript.src='./vendor/lottie_light.min.js';lottieScript.onload=mountPremium;document.head.append(lottieScript);
boot();
