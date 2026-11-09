/**
 * app.js – Alpine.js data function for NF-e → Domínio web interface.
 * Must be loaded BEFORE alpinejs cdn.min.js (which uses defer).
 */

function app() {
  return {
    // ── Navigation ─────────────────────────────────────────────
    page: 'dashboard',          // 'dashboard' | 'regras' | 'processar' | 'clientes' | 'usuarios' | 'configuracoes' | 'sem_acesso'
    tab:  'cfop',               // active rules tab
    processTab: 'pasta',        // 'pasta' | 'upload'
    processScreen: 'operacao',  // 'operacao' | 'revisao'
    // ── Auth ───────────────────────────────────────────────
    authUser: null,
    authUsername: '',
    authPassword: '',
    authErr: '',
    authLoading: false,
    permissionCatalog: [],
    rolePermissions: {},
    userRoles: [],

    // ── Usuários ────────────────────────────────────────────────
    users: [],
    usersLoading: false,
    usersErr: '',
    usersMsg: '',
    userSaving: false,
    userForm: {
      id: null,
      username: '',
      password: '',
      role: 'consulta',
      ativo: true,
      permissions: [],
    },

    // ── Dashboard ──────────────────────────────────────────────
    stats:  { cfop: '…', forn: '…', esp: '…', padrao: '…' },
    recent: [],
    iaMetricasLoading: false,
    iaMetricasDays: 30,
    iaMetricasCnpj: '',
    iaMetricas: {
      total: 0,
      decididas: 0,
      aceitos: 0,
      rejeitados: 0,
      pendentes: 0,
      taxa_aceite: 0,
      top_cfop: [],
      top_clientes: [],
      serie: [],
    },
    iaChartSeries: {
      aceitos: true,
      rejeitados: true,
      pendentes: false,
    },

    // ── Rules ──────────────────────────────────────────────────
    rules:       null,
    rulesLoaded: false,
    savingRules: false,
    saveMsg:     '',
    saveOk:      false,
    rawJson:     '',
    jsonError:   '',

    // ── Rule add-forms ─────────────────────────────────────────
    formCfop:     { descricao: '', cfop: '', acumulador: '' },
    formFornCfop: { descricao: '', cnpj: '', cfop: '', acumulador: '' },
    formForn:     { descricao: '', cnpj: '', acumulador: '' },
    formCfopNcm:  { descricao: '', cfop: '', ncm: '', acumulador: '' },
    formEsp:      { descricao: '', cnpj: '', cfop: '', ncm: '', acumulador: '' },

    // ── Processing ─────────────────────────────────────────────
    pastaXml:   '',
    processClienteCnpj: '',
    processLoteMesAno: '',
    encoding:   'cp1252',
    processing: false,
    processingMode: '',
    processingProgress: 0,
    processingProgressTimer: null,
    processingStage: '',
    reviewActive: false,
    reviewSaving: false,
    reviewSuggesting: false,
    exportingReview: false,
    importingReview: false,
    reviewFilters: {
      atualZero: false,
      cliente: '',
      fornecedor: '',
      produto: '',
      nf: '',
      ncm: '',
      cfop: '',
    },
    result:     null,
    dragOver:   false,

    // ── Simulator ──────────────────────────────────────────────
    simCnpj:    '',
    simCfop:    '',
    simNcm:     '',
    simResult:  null,
    simLoading: false,
    // ── IA ────────────────────────────────────────────────────────────────
    iaStatus:    null,      // { disponivel, modelos, url, provedor }
    iaModel:     'nvidia/nemotron-3-super-120b-a12b:free',  // selected model (OpenRouter default)
    iaItens:     [],        // items without rules from last processing
    iaSugestoes: [],        // AI suggestions
    iaModo:      null,      // 'openrouter' | 'ollama' | 'heuristica'
    iaAviso:     '',
    iaLoading:   false,
    iaSalvoMsg:  '',
    iaManualCfop: '',
    iaManualNcm:  '',
    iaManualDesc: '',
    iaPromptLivre: '',
    iaContextoLivre: '',
    iaClientesSelecionados: [],
    iaFiltrarPorClientes: false,
    iaClienteContextCnpj: '',
    iaClienteContextLoading: false,
    iaClienteContextInfo: null,
    iaClienteContextoAuto: '',
    iaPipelineLoading: false,
    iaPipelineResult: null,
    iaGerarPromptLoading: false,
    iaGerarPromptTexto: '',
    iaGerarPromptCliente: '',
    iaGerarPromptNomeArquivo: '',
    iaGerarRegrasLoading: false,

    // ── Configurações ──────────────────────────────────────────────
    settings: { pasta_base_downloads: '', pasta_base_certificados: '' },
    settingsLoading: false,
    settingsSaving: false,
    folderPickerUnavailable: false,
    settingsErr: '',
    settingsFormPastaBase: '',
    settingsFormPastaBaseCert: '',

    // ── Clientes ──────────────────────────────────────────────
    clientes:      [],
    clienteFiltroBusca: '',
    clienteFiltroCertificado: 'todos', // 'todos' | 'com' | 'sem'
    clienteOrdenarPor: 'razao_social', // 'razao_social' | 'cnpj' | 'cnae' | 'uf' | 'tp_amb' | 'certificado' | 'ult_nsu' | 'ativo'
    clienteOrdenarDir: 'asc', // 'asc' | 'desc'
    clienteForm:   {
      id: null,
      cnpj: '',
      razao_social: '',
      uf: 'SP',
      municipio: '',
      cnae_principal_codigo: '',
      cnae_principal_descricao: '',
      cnaes_secundarios_texto: '',
      tp_amb: '1',
      pasta_destino: '',
      ativo: true,
    },
    clienteSaving: false,
    clienteErr:    '',
    certFileNovo:  null,   // cert a enviar ao criar/editar cliente
    certSenhaNovo: '',
    importBasePath: '',
    importScanning: false,
    importApplying: false,
    importCandidates: [],
    importWarnings: [],
    importBaseUsed: '',
    importLocalFolderLabel: '',
    importErr: '',
    importInfo: '',
    importCertificados: true,
    importUpdateExistingCerts: true,
    importUseSubfolder: true,
    importSubfolder: 'XML\\NF-e',

    // ── Certificado ───────────────────────────────────────────
    certCnpj:    '',
    certFile:    null,
    certSenha:   '',
    certSaving:  false,
    certErr:     '',
    certOkMsg:   '',
    certInfo:    null,    // { titular, valido_ate, expirado }
    certTemCert: false,

    // ── Baixar SEFAZ ──────────────────────────────────────────
    baixarCnpj:   '',
    baixarSenha:  '',
    baixarModo:   'continuar',  // 'continuar' | 'mes'
    baixarMesAno: '',           // "YYYY-MM"
    baixarCooldownUntil: '',
    baixandoXml:  false,
    baixarResult: null,
    baixandoXmlLote: false,
    baixarLoteModo: 'continuar',
    baixarLoteMesAno: '',
    baixarLoteEscopo: 'todos', // 'todos' | 'selecionados'
    baixarLoteClientesSelecionados: [],
    baixarLoteResult: null,
    baixarLoteFiltroResultado: 'todos', // 'todos' | 'ok' | 'falhou' | 'cooldown'
    baixarLoteJobId: '',
    baixarLotePercentual: 0,
    baixarLoteTotalClientes: 0,
    baixarLoteProcessados: 0,
    baixarLoteClienteAtual: null,

    // ── Dashboard de Certificados ─────────────────────────────
    certListaTodos: [],
    certFiltroBusca: '',
    certFiltroStatus: 'todos', // 'todos' | 'com' | 'sem'
    certFiltroAtivo: 'todos',  // 'todos' | 'ativo' | 'inativo'
    certUploadCnpj: '',
    certUploadFile: null,
    certUploadSenha: '',
    certUploadEnviando: false,
    certUploadErro: '',
    certUploadSucesso: '',
      certAutoBasePath: '',
      certAutoLocalFiles: [],
      certAutoLocalFolderLabel: '',
      certAutoScanning: false,
      certAutoApplying: false,
      certAutoScanId: 0,
      certAutoCancelRequested: false,
      certAutoStage: '',
      certAutoProgressCurrent: 0,
      certAutoProgressTotal: 0,
      certAutoServerStage: '',
      certAutoServerProgress: 0,
      certAutoCandidates: [],
      certAutoWarnings: [],
      certAutoInfo: '',
      certAutoErr: '',
      folderBrowserTarget: '',
      folderBrowserCurrentPath: '',
      folderBrowserInputPath: '',
      folderBrowserParentPath: '',
      folderBrowserEntries: [],
      folderBrowserLoading: false,
      folderBrowserErr: '',
      folderBrowserSuggestions: [],

    // ══════════════════════════════════════════════════════════
    // Init
    // ══════════════════════════════════════════════════════════

    async init() {
      await this.authCheck();
      if (!this.authUser) return;
      if (!this.processLoteMesAno) {
        this.processLoteMesAno = new Date().toISOString().slice(0, 7);
      }
      this.page = this.firstAccessiblePage();
      this.loadUiPrefs();
      if (this.hasPermission('dashboard.view')) await this.loadStats();
      if (this.hasPermission('settings.read')) this.loadSettings();
      if (this.hasPermission('ia.use')) this.loadIaStatus();
      if (this.hasPermission('clientes.read')) this.loadClientes();
      if (this.hasPermission('usuarios.manage')) this.loadUsers();
    },

    async authCheck() {
      try {
        const r = await fetch('/api/auth/me').then(x => x.json());
        this.authUser = r.ok ? (r.user || null) : null;
        if (this.authUser) this.page = this.firstAccessiblePage();
      } catch (e) {
        this.authUser = null;
      }
    },

    async authLogin() {
      if (!this.authUsername.trim() || !this.authPassword) return;
      this.authLoading = true;
      this.authErr = '';
      try {
        const r = await fetch('/api/auth/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username: this.authUsername.trim(), password: this.authPassword }),
        }).then(x => x.json());
        if (!r.ok) {
          this.authErr = r.erro || 'Falha no login.';
          return;
        }
        this.authUser = r.user || null;
        this.page = this.firstAccessiblePage();
        this.authPassword = '';
        this.loadUiPrefs();
        if (this.hasPermission('dashboard.view')) await this.loadStats();
        if (this.hasPermission('settings.read')) this.loadSettings();
        if (this.hasPermission('ia.use')) this.loadIaStatus();
        if (this.hasPermission('clientes.read')) this.loadClientes();
        if (this.hasPermission('usuarios.manage')) this.loadUsers();
      } catch (e) {
        this.authErr = String(e);
      } finally {
        this.authLoading = false;
      }
    },

    async authLogout() {
      await fetch('/api/auth/logout', { method: 'POST' });
      this.authUser = null;
      this.authPassword = '';
      this.authErr = '';
      this.permissionCatalog = [];
      this.rolePermissions = {};
      this.userRoles = [];
      this.users = [];
      this.page = 'dashboard';
    },

    hasPermission(permission) {
      const perms = Array.isArray(this.authUser && this.authUser.permissions)
        ? this.authUser.permissions
        : [];
      return perms.includes('*') || perms.includes(String(permission || ''));
    },

    pagePermission(page) {
      const map = {
        dashboard: 'dashboard.view',
        regras: 'regras.read',
        processar: 'processar.execute',
        clientes: 'clientes.read',
          certificados: 'certificados.manage',
        usuarios: 'usuarios.manage',
        configuracoes: 'settings.read',
      };
      return map[String(page || '')] || '';
    },

    canAccessPage(page) {
      const required = this.pagePermission(page);
      return required ? this.hasPermission(required) : page === 'sem_acesso';
    },

    firstAccessiblePage() {
        const preferred = ['dashboard', 'clientes', 'certificados', 'processar', 'regras', 'usuarios', 'configuracoes'];
      return preferred.find((page) => this.canAccessPage(page)) || 'sem_acesso';
    },

    roleLabel(role) {
      const labels = {
        admin: 'Administrador',
        operador: 'Operador',
        consulta: 'Consulta',
        custom: 'Personalizado',
      };
      return labels[String(role || '').toLowerCase()] || String(role || '');
    },

    permissionLabel(permissionKey) {
      const found = (this.permissionCatalog || []).find((item) => item.key === permissionKey);
      return found ? found.label : permissionKey;
    },

    permissionGroups() {
      const groups = {};
      for (const item of (this.permissionCatalog || [])) {
        const group = String(item.group || 'Outros');
        if (!groups[group]) groups[group] = [];
        groups[group].push(item);
      }
      return Object.entries(groups).map(([name, items]) => ({ name, items }));
    },

    userEffectivePermissions(user) {
      return Array.isArray(user && user.effective_permissions) ? user.effective_permissions : [];
    },

    userHasCustomPermission(permissionKey) {
      return Array.isArray(this.userForm.permissions)
        && this.userForm.permissions.includes(permissionKey);
    },

    toggleUserPermission(permissionKey) {
      const current = Array.isArray(this.userForm.permissions) ? [...this.userForm.permissions] : [];
      const idx = current.indexOf(permissionKey);
      if (idx >= 0) current.splice(idx, 1);
      else current.push(permissionKey);
      this.userForm.permissions = current.sort();
    },

    uiPrefsStorageKey() {
      const user = (this.authUser && this.authUser.username) ? String(this.authUser.username) : 'anon';
      return `nfe_dominio_ui_prefs_${user}`;
    },

    loadUiPrefs() {
      const key = this.uiPrefsStorageKey();
      let raw = '';
      try {
        raw = localStorage.getItem(key) || '';
      } catch (e) {
        // fallback silencioso para sessionStorage
      }
      if (!raw) {
        try {
          raw = sessionStorage.getItem(key) || '';
        } catch (e) {
          raw = '';
        }
      }
      if (!raw) return;

      try {
        const prefs = JSON.parse(raw);
        if (prefs && typeof prefs === 'object') {
          const s = prefs.iaChartSeries || {};
          this.iaChartSeries.aceitos = s.aceitos !== undefined ? !!s.aceitos : this.iaChartSeries.aceitos;
          this.iaChartSeries.rejeitados = s.rejeitados !== undefined ? !!s.rejeitados : this.iaChartSeries.rejeitados;
          this.iaChartSeries.pendentes = s.pendentes !== undefined ? !!s.pendentes : this.iaChartSeries.pendentes;

          if (prefs.iaMetricasDays !== undefined) {
            const d = parseInt(prefs.iaMetricasDays, 10);
            if ([7, 30, 90, 180].includes(d)) this.iaMetricasDays = d;
          }
        }
      } catch (e) {
        // ignora preferências inválidas
      }
    },

    saveUiPrefs() {
      const key = this.uiPrefsStorageKey();
      const payload = {
        iaChartSeries: {
          aceitos: !!this.iaChartSeries.aceitos,
          rejeitados: !!this.iaChartSeries.rejeitados,
          pendentes: !!this.iaChartSeries.pendentes,
        },
        iaMetricasDays: this.iaMetricasDays,
      };
      const raw = JSON.stringify(payload);
      try {
        localStorage.setItem(key, raw);
      } catch (e) {
        // fallback silencioso
      }
      try {
        sessionStorage.setItem(key, raw);
      } catch (e) {
        // sem storage disponível
      }
    },

    resetUiPrefs() {
      const key = this.uiPrefsStorageKey();

      this.iaMetricasDays = 30;
      this.iaChartSeries.aceitos = true;
      this.iaChartSeries.rejeitados = true;
      this.iaChartSeries.pendentes = false;

      try {
        localStorage.removeItem(key);
      } catch (e) {
        // ignora
      }
      try {
        sessionStorage.removeItem(key);
      } catch (e) {
        // ignora
      }

      this.saveUiPrefs();
      this.loadIaMetricas();
    },

    certAutoBaseStorageKey() {
      const user = (this.authUser && this.authUser.username) ? String(this.authUser.username) : 'anon';
      return `nfe_dominio_cert_auto_base_${user}`;
    },

    _isAbsolutePath(value) {
      const v = String(value || '').trim();
      if (!v) return false;
      if (v.startsWith('/') || v.startsWith('\\\\')) return true;
      if (v.startsWith('~/')) return true;
      return /^[A-Za-z]:[\\/]/.test(v);
    },

    _persistCertAutoBasePath(value) {
      const val = String(value || '').trim();
      if (!val || !this._isAbsolutePath(val)) return;
      const key = this.certAutoBaseStorageKey();
      try {
        localStorage.setItem(key, val);
      } catch (e) {
        // ignora indisponibilidade de storage
      }
      try {
        sessionStorage.setItem(key, val);
      } catch (e) {
        // ignora indisponibilidade de storage
      }
    },

    _resolveDefaultCertAutoBasePath() {
      const fromSettingsCert = String(this.settingsFormPastaBaseCert || this.settings.pasta_base_certificados || '').trim();
      if (this._isAbsolutePath(fromSettingsCert)) return fromSettingsCert;

      const key = this.certAutoBaseStorageKey();
      try {
        const fromLocal = String(localStorage.getItem(key) || '').trim();
        if (this._isAbsolutePath(fromLocal)) return fromLocal;
      } catch (e) {
        // ignora indisponibilidade de storage
      }
      try {
        const fromSession = String(sessionStorage.getItem(key) || '').trim();
        if (this._isAbsolutePath(fromSession)) return fromSession;
      } catch (e) {
        // ignora indisponibilidade de storage
      }

      const fromDownloads = String(this.settingsFormPastaBase || this.settings.pasta_base_downloads || '').trim();
      return this._isAbsolutePath(fromDownloads) ? fromDownloads : '';
    },


    // ══════════════════════════════════════════════════════════
    // Dashboard
    // ══════════════════════════════════════════════════════════

    async loadStats() {
      try {
        const [s, r] = await Promise.all([
          fetch('/api/stats').then(r => r.json()),
          fetch('/api/recent').then(r => r.json()),
        ]);
        this.stats  = s;
        this.recent = r;
        this.loadIaMetricas();
      } catch (e) {
        console.error('loadStats:', e);
      }
    },

    async loadIaMetricas() {
      this.iaMetricasLoading = true;
      try {
        const params = new URLSearchParams();
        params.set('days', String(this.iaMetricasDays || 30));
        if (this.iaMetricasCnpj) params.set('cnpj', this.iaMetricasCnpj);
        const r = await fetch(`/api/ia/metricas?${params.toString()}`).then(x => x.json());
        if (r.ok && r.metricas) {
          this.iaMetricas = r.metricas;
        }
        this.saveUiPrefs();
      } catch (e) {
        console.error('loadIaMetricas:', e);
      } finally {
        this.iaMetricasLoading = false;
      }
    },

    iaSerieDias() {
      return Array.isArray(this.iaMetricas?.serie) ? this.iaMetricas.serie : [];
    },

    iaChartActiveFields() {
      const fields = [];
      if (this.iaChartSeries.aceitos) fields.push('aceitos');
      if (this.iaChartSeries.rejeitados) fields.push('rejeitados');
      if (this.iaChartSeries.pendentes) fields.push('pendentes');
      return fields;
    },

    iaChartMaxY() {
      const serie = this.iaSerieDias();
      if (!serie.length) return 1;
      const fields = this.iaChartActiveFields();
      if (!fields.length) return 1;
      const maxVal = Math.max(...serie.map((d) => Math.max(...fields.map((f) => Number(d[f] || 0)))));
      return Math.max(1, maxVal);
    },

    iaChartPath(field) {
      if (!this.iaChartSeries[field]) return '';
      const serie = this.iaSerieDias();
      if (!serie.length) return '';

      const w = 1000;
      const h = 220;
      const left = 40;
      const right = 20;
      const top = 15;
      const bottom = 25;
      const plotW = w - left - right;
      const plotH = h - top - bottom;
      const maxY = this.iaChartMaxY();

      const step = serie.length > 1 ? (plotW / (serie.length - 1)) : 0;
      const points = serie.map((d, i) => {
        const x = left + (step * i);
        const raw = Number(d[field] || 0);
        const y = top + (plotH - ((raw / maxY) * plotH));
        return `${i === 0 ? 'M' : 'L'} ${x.toFixed(2)} ${y.toFixed(2)}`;
      });
      return points.join(' ');
    },

    iaChartPoints(field) {
      if (!this.iaChartSeries[field]) return [];
      const serie = this.iaSerieDias();
      if (!serie.length) return [];

      const w = 1000;
      const h = 220;
      const left = 40;
      const right = 20;
      const top = 15;
      const bottom = 25;
      const plotW = w - left - right;
      const plotH = h - top - bottom;
      const maxY = this.iaChartMaxY();

      const step = serie.length > 1 ? (plotW / (serie.length - 1)) : 0;
      return serie.map((d, i) => {
        const x = left + (step * i);
        const raw = Number(d[field] || 0);
        const y = top + (plotH - ((raw / maxY) * plotH));
        return {
          x: x.toFixed(2),
          y: y.toFixed(2),
          valor: raw,
          dia: d.dia,
        };
      });
    },

    iaChartLabelStart() {
      const serie = this.iaSerieDias();
      if (!serie.length) return '';
      return String(serie[0].dia || '');
    },

    iaChartLabelEnd() {
      const serie = this.iaSerieDias();
      if (!serie.length) return '';
      return String(serie[serie.length - 1].dia || '');
    },


    // ══════════════════════════════════════════════════════════
    // Rules
    // ══════════════════════════════════════════════════════════

    async loadRules() {
      if (this.rulesLoaded) return;
      this.rules = null;
      try {
        const data = await fetch('/api/regras').then(r => r.json());
        this._cleanRules(data);
        this.rules       = data;
        this.rawJson     = JSON.stringify(data, null, 2);
        this.rulesLoaded = true;
      } catch (e) {
        console.error('loadRules:', e);
      }
    },

    async forceReloadRules() {
      this.rulesLoaded = false;
      this.rules       = null;
      await this.loadRules();
    },

    /** Remove example / disabled entries that come from the default JSON. */
    _cleanRules(data) {
      const keys = [
        'regras_por_cfop', 'regras_por_cfop_ncm',
        'regras_por_fornecedor', 'regras_por_fornecedor_cfop',
        'regras_por_fornecedor_ncm', 'regras_especificas',
      ];
      for (const k of keys) {
        if (Array.isArray(data[k])) {
          data[k] = data[k].filter(r => r._ativo !== false && !r._exemplo);
        } else {
          data[k] = [];
        }
      }
    },

    syncRawJson() {
      this.rawJson  = JSON.stringify(this.rules, null, 2);
      this.jsonError = '';
    },

    applyRawJson() {
      try {
        const parsed  = JSON.parse(this.rawJson);
        this.rules    = parsed;
        this.jsonError = '';
        this._showMsg(true, 'JSON aplicado! Clique em "Salvar Regras" para persistir.');
      } catch (e) {
        this.jsonError = 'JSON inválido: ' + e.message;
      }
    },

    async saveRules() {
      this.savingRules = true;
      this.saveMsg     = '';
      try {
        const r = await fetch('/api/regras', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify(this.rules),
        }).then(r => r.json());
        this._showMsg(r.ok, r.message);
        if (r.ok) await this.loadStats();
      } catch (e) {
        this._showMsg(false, 'Erro ao salvar: ' + e.message);
      } finally {
        this.savingRules = false;
      }
    },

    _showMsg(ok, msg) {
      this.saveOk  = ok;
      this.saveMsg = msg;
      setTimeout(() => this.saveMsg = '', 4000);
    },

    // ── Helper: split comma-separated string into trimmed array ──
    toArr(str) {
      return (str || '').split(',').map(s => s.trim()).filter(Boolean);
    },

    // ── Add rule helpers ──────────────────────────────────────

    addCfopRule() {
      const f = this.formCfop;
      if (!f.cfop || !f.acumulador) return;
      this.rules.regras_por_cfop.push({
        descricao:   f.descricao,
        cfop:        this.toArr(f.cfop),
        acumulador:  parseInt(f.acumulador),
      });
      this.formCfop = { descricao: '', cfop: '', acumulador: '' };
    },

    addFornCfopRule() {
      const f = this.formFornCfop;
      if (!f.cnpj || !f.cfop || !f.acumulador) return;
      this.rules.regras_por_fornecedor_cfop.push({
        descricao:  f.descricao,
        cnpj:       f.cnpj.replace(/\D/g, ''),
        cfop:       this.toArr(f.cfop),
        acumulador: parseInt(f.acumulador),
      });
      this.formFornCfop = { descricao: '', cnpj: '', cfop: '', acumulador: '' };
    },

    addFornRule() {
      const f = this.formForn;
      if (!f.cnpj || !f.acumulador) return;
      this.rules.regras_por_fornecedor.push({
        descricao:  f.descricao,
        cnpj:       f.cnpj.replace(/\D/g, ''),
        acumulador: parseInt(f.acumulador),
      });
      this.formForn = { descricao: '', cnpj: '', acumulador: '' };
    },

    addCfopNcmRule() {
      const f = this.formCfopNcm;
      if (!f.cfop || !f.ncm || !f.acumulador) return;
      this.rules.regras_por_cfop_ncm.push({
        descricao:  f.descricao,
        cfop:       this.toArr(f.cfop),
        ncm:        this.toArr(f.ncm),
        acumulador: parseInt(f.acumulador),
      });
      this.formCfopNcm = { descricao: '', cfop: '', ncm: '', acumulador: '' };
    },

    addEspRule() {
      const f = this.formEsp;
      if (!f.cnpj || !f.cfop || !f.ncm || !f.acumulador) return;
      this.rules.regras_especificas.push({
        descricao:  f.descricao,
        cnpj:       f.cnpj.replace(/\D/g, ''),
        cfop:       this.toArr(f.cfop),
        ncm:        this.toArr(f.ncm),
        acumulador: parseInt(f.acumulador),
      });
      this.formEsp = { descricao: '', cnpj: '', cfop: '', ncm: '', acumulador: '' };
    },

    deleteRule(type, idx) {
      if (!confirm('Remover esta regra?')) return;
      this.rules[type].splice(idx, 1);
    },


    // ══════════════════════════════════════════════════════════
    // Processing
    // ══════════════════════════════════════════════════════════

    async processar() {
      if (!this.processClienteCnpj) {
        this.result = { ok: false, message: 'Selecione um cliente para processar os XMLs.' };
        return;
      }
      if (!this.pastaXml.trim()) return;
      this.processScreen = 'operacao';
      this.processing = true;
      this.result     = null;
      try {
        const payload = {
          pasta_xml: this.pastaXml,
          encoding: this.encoding,
          cliente_cnpj: this.processClienteCnpj || '',
        };
        this.result = await this.requestApiWithFallback(
          ['/api/processar/previa'],
          {
            method:  'POST',
            headers: { 'Content-Type': 'application/json' },
            body:    JSON.stringify(payload),
          }
        );
        if (this.result.ok) {
          if (this.result.preparacao || Array.isArray(this.result.review_rows)) {
            this.prepareReviewRows();
          } else {
            if (this.result.uid) {
              this.baixarTxtGerado(this.result.uid);
            }
            await this.loadStats();
          }
        }
      } catch (e) {
        this.result = { ok: false, message: 'Erro de conexão: ' + e.message };
      } finally {
        this.processing = false;
      }
    },

    async processarLote() {
      const mesAno = String(this.processLoteMesAno || '').trim();
      if (!/^\d{4}-\d{2}$/.test(mesAno)) {
        this.result = { ok: false, message: 'Informe o ano-mês no formato AAAA-MM.' };
        return;
      }

      this.processScreen = 'operacao';
      this.processing = true;
      this.startProcessingProgress('lote');
      this.processingStage = 'Iniciando prévia do lote…';
      this.result = null;
      try {
        const payload = {
          mes_ano: mesAno,
          encoding: this.encoding,
        };
        const init = {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        };
        // Endpoint assíncrono (novo). Se o servidor ainda for antigo (404),
        // cai automaticamente no endpoint síncrono de compatibilidade.
        const start = await this.requestApiWithFallback(
          ['/api/processar/lote/previa/iniciar', '/api/processar/lote/previa'],
          init
        );

        let final = null;
        if (start && start.ok && start.job_id) {
          const limite = Date.now() + 30 * 60 * 1000;
          while (Date.now() < limite) {
            await new Promise(resolve => setTimeout(resolve, 2000));
            const status = await this.requestApiWithFallback(
              [`/api/processar/lote/previa/status/${start.job_id}`],
              { method: 'GET' }
            );
            if (!status || !status.ok) {
              final = status || { ok: false, message: 'Falha ao consultar o progresso da prévia.' };
              break;
            }
            const job = status.job || {};
            const pct = Number(job.percentual || 0);
            if (pct > 0) {
              this.processingProgress = Math.max(
                Number(this.processingProgress || 0),
                Math.min(95, pct)
              );
            }
            this.processingStage = this.loteEtapaLabel(job);
            if (job.status === 'done') {
              final = job.ok && status.result
                ? status.result
                : { ok: false, message: job.message || job.erro || 'Não foi possível gerar a prévia do lote.' };
              break;
            }
          }
          if (!final) {
            final = { ok: false, message: 'A prévia demorou mais que o esperado. Tente novamente.' };
          }
        } else {
          final = start || { ok: false, message: 'Falha ao iniciar a prévia do lote.' };
        }

        this.result = final;
        if (this.result && this.result.ok) {
          if (this.result.preparacao || Array.isArray(this.result.review_rows)) {
            this.prepareReviewRows();
          }
        }
      } catch (e) {
        this.result = { ok: false, message: 'Erro de conexão: ' + e.message };
      } finally {
        this.processing = false;
        this.processingStage = '';
        this.stopProcessingProgress();
      }
    },

    loteEtapaLabel(job) {
      const etapa = String((job && job.etapa) || '');
      const atual = Number((job && job.clientes_processados) || 0);
      const total = Number((job && job.clientes_total) || 0);
      if (etapa === 'varrendo_pastas') {
        return total > 0
          ? `Varrendo pastas dos clientes (${atual}/${total})…`
          : 'Varrendo pastas dos clientes…';
      }
      if (etapa === 'arquivos_encontrados') return 'Arquivos encontrados. Preparando leitura…';
      if (etapa === 'lendo_xmls') return 'Lendo XMLs de entrada e montando itens…';
      if (etapa === 'processando_clientes') {
        return total > 0
          ? `Classificando itens por cliente (${atual}/${total})…`
          : 'Classificando itens por cliente…';
      }
      if (etapa === 'montando_previa') return 'Montando prévia do lote…';
      if (etapa === 'concluido') return 'Prévia concluída.';
      return 'Processando lote…';
    },

    startProcessingProgress(mode) {
      this.stopProcessingProgress();
      this.processingMode = mode || '';
      this.processingProgress = mode === 'lote' ? 8 : 18;
      if (mode !== 'lote') return;
      this.processingProgressTimer = setInterval(() => {
        const current = Number(this.processingProgress || 0);
        const next = current < 45
          ? current + 7
          : current < 72
            ? current + 4
            : current < 90
              ? current + 2
              : current;
        this.processingProgress = Math.min(next, 90);
      }, 450);
    },

    stopProcessingProgress() {
      if (this.processingProgressTimer) {
        clearInterval(this.processingProgressTimer);
        this.processingProgressTimer = null;
      }
      this.processingMode = '';
      this.processingProgress = 0;
    },

    async aplicarPastaClienteProcesso() {
      const c = this.clientes.find(x => x.cnpj === this.processClienteCnpj);
      if (c && c.pasta_destino) {
        this.pastaXml = c.pasta_destino;
        return;
      }
      this.pastaXml = ''
    },



    async processarUpload(event) {
      if (!this.processClienteCnpj) {
        this.result = { ok: false, message: 'Selecione o cliente destinatário antes de enviar os XMLs.' };
        event.target.value = '';
        return;
      }
      const files = event.target.files;
      if (!files || files.length === 0) return;
      await this._uploadFiles(files);
      event.target.value = '';   // reset input so same files can be re-selected
    },

    handleDrop(event) {
      this.dragOver = false;
      if (!this.processClienteCnpj) {
        this.result = { ok: false, message: 'Selecione o cliente destinatário antes de enviar os XMLs.' };
        return;
      }
      const files = [...event.dataTransfer.files].filter(f => f.name.toLowerCase().endsWith('.xml'));
      if (files.length === 0) return;
      this._uploadFiles(files);
    },

    async _uploadFiles(files) {
      if (!this.processClienteCnpj) {
        this.result = { ok: false, message: 'Selecione o cliente destinatário antes de enviar os XMLs.' };
        return;
      }
      this.processScreen = 'operacao';
      this.processing = true;
      this.result     = null;
      const fd = new FormData();
      for (const f of files) fd.append('xmls', f);
      fd.append('encoding', this.encoding);
      fd.append('cliente_cnpj', this.processClienteCnpj || '');
      try {
        this.result = await this.requestApiWithFallback(
          ['/api/processar/upload/previa'],
          { method: 'POST', body: fd }
        );
        if (this.result.ok) {
          if (this.result.preparacao || Array.isArray(this.result.review_rows)) {
            this.prepareReviewRows();
          } else {
            if (this.result.uid) {
              this.baixarTxtGerado(this.result.uid);
            }
            await this.loadStats();
          }
        }
      } catch (e) {
        this.result = { ok: false, message: 'Erro de conexão: ' + e.message };
      } finally {
        this.processing = false;
      }
    },

    prepareReviewRows() {
      if (!this.result || !Array.isArray(this.result.review_rows)) return;
      this.result.review_rows = this.result.review_rows.map((row) => ({
        ...row,
        acumulador_novo: row.acumulador_novo !== undefined && row.acumulador_novo !== null
          ? row.acumulador_novo
          : row.acumulador_atual,
        motivo_ajuste: row.motivo_ajuste || '',
        acumulador_sugerido: row.acumulador_sugerido ?? row.acumulador_atual,
        motivo_sugerido: row.motivo_sugerido || row.motivo_atual || '',
        modo_sugerido: row.modo_sugerido || 'regras',
        sugestao_feedback: row.sugestao_feedback || '',
        _sugerindo: false,
      }));
      this.resetReviewFilters();
      this.reviewActive = true;
      this.processScreen = 'revisao';
    },

    resetReviewFilters() {
      this.reviewFilters = {
        atualZero: false,
        cliente: '',
        fornecedor: '',
        produto: '',
        nf: '',
        ncm: '',
        cfop: '',
      };
    },

    filteredReviewRows() {
      if (!this.result || !Array.isArray(this.result.review_rows)) return [];
      const filters = this.reviewFilters || {};
      const cliente = String(filters.cliente || '').trim().toLowerCase();
      const fornecedor = String(filters.fornecedor || '').trim().toLowerCase();
      const produto = String(filters.produto || '').trim().toLowerCase();
      const nf = String(filters.nf || '').trim().toLowerCase();
      const ncm = String(filters.ncm || '').trim().toLowerCase();
      const cfop = String(filters.cfop || '').trim().toLowerCase();
      const atualZero = !!filters.atualZero;

      return this.result.review_rows.filter((row) => {
        if (atualZero && Number(row.acumulador_atual || 0) !== 0) return false;
        if (cliente) {
          const clienteText = `${row.process_cliente_razao || ''} ${row.process_cliente_cnpj || ''}`.toLowerCase();
          if (!clienteText.includes(cliente)) return false;
        }
        if (fornecedor) {
          const fornecedorText = `${row.razao_social || ''} ${row.cliente_cnpj || ''}`.toLowerCase();
          if (!fornecedorText.includes(fornecedor)) return false;
        }
        if (produto && !String(row.produto || '').toLowerCase().includes(produto)) return false;
        if (nf) {
          const nfText = `${row.n_nf || ''} ${row.item_indice || ''}`.toLowerCase();
          if (!nfText.includes(nf)) return false;
        }
        if (ncm && !String(row.ncm || '').toLowerCase().includes(ncm)) return false;
        if (cfop && !String(row.cfop || '').toLowerCase().includes(cfop)) return false;
        return true;
      });
    },

    reviewRowsChanged() {
      if (!this.result || !Array.isArray(this.result.review_rows)) return [];
      return this.result.review_rows.filter((row) => String(row.acumulador_novo ?? '') !== String(row.acumulador_atual ?? '') && !row.sugestao_automatica_aplicada);
    },

    filteredReviewRowsChanged() {
      return this.filteredReviewRows().filter((row) => String(row.acumulador_novo ?? '') !== String(row.acumulador_atual ?? ''));
    },

    reviewHasMissingReason() {
      return this.reviewRowsChanged().some((row) => !String(row.motivo_ajuste || '').trim());
    },

    reviewHasInvalidAccumulator() {
      if (!this.result || !Array.isArray(this.result.review_rows)) return true;
      return this.result.review_rows.some((row) => {
        const valor = Number(row.acumulador_novo);
        return !Number.isInteger(valor) || valor <= 0;
      });
    },

    async sugerirAcumuladorLinha(row) {
      if (!row || row._sugerindo || !row.cfop) return;
      const accAntes = String(row.acumulador_novo ?? '');
      const motivoAntes = String(row.motivo_sugerido || '');
      const tinhaAjusteManual = String(row.acumulador_novo ?? '') !== String(row.acumulador_atual ?? '');
      row._sugerindo = true;
      row.sugestao_feedback = '';
      
      // Limpar sugestão anterior ao iniciar nova busca
      row.acumulador_novo = '';
      row.motivo_ajuste = '';
      
      try {
        const resp = await fetch('/api/processar/sugerir-ajuste', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cliente_cnpj: row.process_cliente_cnpj || this.result?.cliente_cnpj || this.processClienteCnpj || '',
            cnpj: row.cliente_cnpj || this.processClienteCnpj || '',
            razao_social: row.razao_social || '',
            cfop: row.cfop || '',
            cfop_entrada: row.cfop_entrada || '',
            ncm: row.ncm || '',
            codigo_item: row.codigo_item || '',
            produto: row.produto || '',
          }),
        });
        const data = await this.parseApiResponse(resp);
        if (!data.ok) {
          this.result = { ...(this.result || {}), message: data.message || 'Não foi possível sugerir o acumulador.' };
          return;
        }
        row.acumulador_sugerido = data.acumulador_sugerido;
        row.motivo_sugerido = data.motivo_sugerido || '';
        row.modo_sugerido = data.modo || 'regras';
        
        // Sempre preencher com a nova sugestão
        if (data.acumulador_sugerido !== undefined && data.acumulador_sugerido !== null) {
          row.acumulador_novo = data.acumulador_sugerido;
        }
        if (data.cfop_entrada_sugerido) {
          row.cfop_entrada = data.cfop_entrada_sugerido;
        }
        row.motivo_ajuste = (data.motivo_sugerido || '').replace(/^\[[^\]]+\]\s*/, '');
        
        const modoLabel = data.modo === 'openrouter'
          ? 'OpenRouter'
          : data.modo === 'github'
            ? 'GitHub Models'
            : data.modo === 'ollama'
              ? 'Ollama'
              : data.modo === 'heuristica'
                ? 'Heurística'
                : 'Regras';
        row.sugestao_feedback = `Sugestão ${data.acumulador_sugerido} aplicada via ${modoLabel}.`;
        
        if (data.aviso) {
          this.result = { ...(this.result || {}), message: data.aviso };
        }
      } catch (e) {
        this.result = { ...(this.result || {}), message: 'Erro de conexão: ' + e.message };
      } finally {
        row._sugerindo = false;
      }
    },

    reviewRowKey(row) {
      if (!row) return '';
      if (row.chave_linha) return String(row.chave_linha);
      return [
        row.process_cliente_cnpj, row.cliente_cnpj, row.n_nf, row.serie, row.item_indice,
      ].map((v) => String(v ?? '').trim()).join('|');
    },

    async exportarRevisaoExcel() {
      const rows = (this.result && Array.isArray(this.result.review_rows)) ? this.result.review_rows : [];
      if (!rows.length) {
        this.result = { ...(this.result || {}), ok: false, message: 'Não há linhas de revisão para exportar.' };
        return;
      }
      this.exportingReview = true;
      try {
        const resp = await fetch('/api/revisao/exportar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ rows }),
        });
        if (!resp.ok) {
          const data = await resp.json().catch(() => ({}));
          this.result = {
            ...(this.result || {}),
            message: data.message || data.erro || 'Não foi possível exportar a revisão.',
          };
          return;
        }
        const blob = await resp.blob();
        const disposition = resp.headers.get('Content-Disposition') || '';
        const match = /filename="?([^";]+)"?/i.exec(disposition);
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = match ? match[1] : 'revisao_ampliada.xlsx';
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(link.href);
        this.result = {
          ...(this.result || {}),
          message: `Planilha exportada com ${rows.length} linha(s). Edite as colunas “Acumulador Novo” e “Motivo do Ajuste” e use “Importar Excel” para aplicar.`,
        };
      } catch (e) {
        this.result = { ...(this.result || {}), message: 'Erro de conexão: ' + e.message };
      } finally {
        this.exportingReview = false;
      }
    },

    async importarRevisaoExcel(event) {
      const input = event.target;
      const arquivo = input.files && input.files[0];
      if (!arquivo) return;
      if (!this.result || !Array.isArray(this.result.review_rows)) {
        input.value = '';
        return;
      }
      this.importingReview = true;
      try {
        const fd = new FormData();
        fd.append('planilha', arquivo);
        const resp = await fetch('/api/revisao/importar', { method: 'POST', body: fd });
        const data = await this.parseApiResponse(resp);
        if (!data.ok) {
          const detalhes = (data.erros || []).slice(0, 5)
            .map((e) => `linha ${e.linha}: ${e.erro}`).join(' | ');
          this.result = {
            ...(this.result || {}),
            message: (data.message || 'Não foi possível importar a planilha.')
              + (detalhes ? ` (${detalhes})` : ''),
          };
          return;
        }

        const porChave = new Map(this.result.review_rows.map((row) => [this.reviewRowKey(row), row]));
        let aplicadas = 0;
        let naoEncontradas = 0;
        for (const linha of (data.linhas || [])) {
          const row = porChave.get(String(linha.chave_linha || ''));
          if (!row) {
            naoEncontradas += 1;
            continue;
          }
          row.acumulador_novo = linha.acumulador_novo;
          row.motivo_ajuste = linha.motivo_ajuste || '';
          aplicadas += 1;
        }

        const partes = [`Importação concluída: ${aplicadas} linha(s) aplicada(s).`];
        if (naoEncontradas) {
          partes.push(`${naoEncontradas} linha(s) do arquivo não correspondem à prévia atual (refaça a prévia e importe de novo).`);
        }
        const erros = data.erros || [];
        if (erros.length) {
          const amostra = erros.slice(0, 3).map((e) => `linha ${e.linha}: ${e.erro}`).join('; ');
          partes.push(`${erros.length} linha(s) com erro — corrija e reimporte: ${amostra}${erros.length > 3 ? ' …' : ''}`);
        }
        this.result = { ...(this.result || {}), message: partes.join(' ') };
      } catch (e) {
        this.result = { ...(this.result || {}), message: 'Erro de conexão: ' + e.message };
      } finally {
        this.importingReview = false;
        input.value = '';
      }
    },

    async confirmarRevisao() {
      if (!this.result || !this.result.ok) return;
      const revisao = Array.isArray(this.result.review_rows) ? this.result.review_rows : [];
      const ajustados = revisao.filter((row) => String(row.acumulador_novo ?? '') !== String(row.acumulador_atual ?? ''));
      if (this.reviewHasInvalidAccumulator()) {
        this.result.message = 'Informe um acumulador válido em todas as linhas alteradas.';
        return;
      }
      if (this.reviewHasMissingReason()) {
        this.result.message = 'Informe o motivo para cada ajuste antes de confirmar.';
        return;
      }

      this.reviewSaving = true;
      try {
        const ajustes = ajustados.map((row) => ({
          process_cliente_cnpj: row.process_cliente_cnpj || this.processClienteCnpj || '',
          // Compat legado: cliente_cnpj no ajuste representa o fornecedor da linha.
          cliente_cnpj: row.cliente_cnpj || '',
          cnpj: row.cliente_cnpj || this.processClienteCnpj || '',
          razao_social: row.razao_social || '',
          cfop: row.cfop || '',
          ncm: row.ncm || '',
          codigo_item: row.codigo_item || '',
          produto: row.produto || '',
          n_nf: row.n_nf || '',
          serie: row.serie || '',
          item_indice: row.item_indice,
          acumulador_atual: row.acumulador_atual,
          acumulador_novo: row.acumulador_novo,
          motivo: row.motivo_ajuste || row.motivo_sugerido || 'Sugestão automática validada',
        }));

        const resp = await fetch('/api/processar/revisar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            source_kind: this.result.source_kind || 'pasta',
            source_ref: this.result.source_ref || this.pastaXml,
            pasta_xml: this.result.source_kind === 'pasta'
              ? (this.result.source_ref || this.pastaXml)
              : '',
            cliente_cnpj: this.processClienteCnpj || '',
            encoding: this.encoding,
            revisao_confirmada: true,
            ajustes,
          }),
        });
        const data = await this.parseApiResponse(resp);
        this.result = data;
        if (this.result.ok) {
          const recebidos = Number(this.result.ajustes_recebidos || 0);
          const porRegras = Number(this.result.ajustes_aplicados || 0);
          const rotasTransferencia = Number(this.result.rotas_transferencia_aplicadas || 0);
          const forcados = Number(this.result.ajustes_forcados_itens || 0);
          this.result.message = `Ajustes recebidos: ${recebidos} | Regras atualizadas: ${porRegras} | Rotas de transferência registradas: ${rotasTransferencia} | Itens forçados no TXT: ${forcados}.`;
          this.reviewActive = false;
          this.processScreen = 'operacao';
          if (this.result.uid) {
            this.baixarTxtGerado(this.result.uid);
          }
          await this.loadStats();
        }
      } catch (e) {
        this.result = { ok: false, message: 'Erro de conexão: ' + e.message };
      } finally {
        this.reviewSaving = false;
      }
    },

    baixarTxtGerado(uid) {
      const token = String(uid || '').replace(/[^A-Za-z0-9]/g, '').slice(0, 10);
      if (!token) return;
      const a = document.createElement('a');
      a.href = `/api/download/${token}`;
      a.style.display = 'none';
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
    },

    async requestApiWithFallback(urls, init) {
      const list = Array.isArray(urls) ? urls : [urls];
      let last = { ok: false, message: 'Nenhum endpoint informado.' };

      for (let i = 0; i < list.length; i++) {
        const url = list[i];
        let resp;
        try {
          resp = await fetch(url, init);
        } catch (e) {
          last = { ok: false, message: `Erro de conexão em ${url}: ${e.message}` };
          continue;
        }

        const data = await this.parseApiResponse(resp, url);
        last = data;

        if (resp.status === 404 && i < list.length - 1) {
          continue;
        }
        return data;
      }

      return last;
    },

    async parseApiResponse(resp, endpoint = '') {
      const ct = (resp.headers.get('content-type') || '').toLowerCase();
      if (ct.includes('application/json')) {
        const data = await resp.json();
        if (data && typeof data === 'object') {
          if (!data.message && data.erro) data.message = data.erro;
          return data;
        }
        return { ok: false, message: 'Resposta JSON inválida.' };
      }

      const raw = await resp.text();
      const preview = String(raw || '').trim().slice(0, 120);
      return {
        ok: false,
        message: `Resposta inválida do servidor (${resp.status})${endpoint ? ` em ${endpoint}` : ''}. ${preview || 'Sem conteúdo.'}`,
      };
    },


    // ══════════════════════════════════════════════════════════
    // Simulator
    // ══════════════════════════════════════════════════════════

    async testar() {
      if (!this.simCfop.trim()) return;
      this.simLoading = true;
      this.simResult  = null;
      try {
        this.simResult = await fetch('/api/testar', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify({ cnpj: this.simCnpj, cfop: this.simCfop, ncm: this.simNcm }),
        }).then(r => r.json());
      } catch (e) {
        this.simResult = { acumulador: '?', motivo: 'Erro: ' + e.message };
      } finally {
        this.simLoading = false;
      }
    },


    // ══════════════════════════════════════════════════════════
    // IA
    // ════════════════════════════════════════════════════════

    async loadIaStatus() {
      try {
        const s = await fetch('/api/ia/status').then(r => r.json());
        this.iaStatus = s;
        // Prefere OpenRouter; senão pega o primeiro disponível
        if (s.disponivel) {
          if (s.openrouter && s.openrouter.disponivel) {
            this.iaModel = s.openrouter.modelo;
          } else if (s.modelos.length > 0) {
            this.iaModel = s.modelos[0];
          }
        }
      } catch (e) {
        this.iaStatus = { disponivel: false, modelos: [], provedor: 'nenhum' };
      }
    },

    async iaAnalisar() {
      if (!this.iaItens.length) return;
      this.iaLoading   = true;
      this.iaSugestoes = [];
      this.iaModo      = null;
      this.iaAviso     = '';
      try {
        const clientesSelecionados = this.iaFiltrarPorClientes
          ? this.iaClientesSelecionados
          : [];

        const r = await fetch('/api/ia/sugerir', {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify({
            itens: this.iaItens,
            model: this.iaModel,
            prompt_usuario: this.iaPromptLivre,
            contexto_usuario: this.iaContextoLivre,
            contexto_cliente_auto: this.iaClienteContextoAuto,
            clientes_cnpj: clientesSelecionados,
          }),
        }).then(r => r.json());

        if (r.ok) {
          // Mark all suggestions as pending
          this.iaSugestoes = r.sugestoes.map(s => ({ ...s, _aceito: false, _rejeitado: false }));
          this.iaModo      = r.modo;
          this.iaAviso     = r.aviso || '';
          if (r.itens_analisados !== undefined) {
            const msgItens = `${r.itens_analisados} item(ns) analisado(s).`;
            this.iaAviso = this.iaAviso ? `${msgItens} ${this.iaAviso}` : msgItens;
          }
        } else {
          this.iaAviso = r.message || 'Erro desconhecido';
        }
      } catch (e) {
        this.iaAviso = 'Erro de conexão: ' + e.message;
      } finally {
        this.iaLoading = false;
      }
    },

    async iaCarregarContextoCliente() {
      if (!this.iaClienteContextCnpj) {
        this.iaAviso = 'Selecione um cliente para carregar contexto.';
        return;
      }
      this.iaClienteContextLoading = true;
      this.iaAviso = '';
      try {
        const r = await fetch(`/api/ia/contexto-cliente/${this.iaClienteContextCnpj}`).then(x => x.json());
        if (!r.ok) {
          this.iaAviso = r.erro || 'Erro ao carregar contexto do cliente.';
          return;
        }
        this.iaClienteContextInfo = r;
        this.iaClienteContextoAuto = r.contexto || '';

        if (!this.iaFiltrarPorClientes) this.iaFiltrarPorClientes = true;
        if (!this.iaClientesSelecionados.includes(this.iaClienteContextCnpj)) {
          this.iaClientesSelecionados = [...this.iaClientesSelecionados, this.iaClienteContextCnpj];
        }
      } catch (e) {
        this.iaAviso = String(e);
      } finally {
        this.iaClienteContextLoading = false;
      }
    },

    iaAceitar(idx) {
      const s = this.iaSugestoes[idx];
      s._aceito = true;
    },

    iaRejeitar(idx) {
      this.iaSugestoes[idx]._rejeitado = true;
    },

    iaAceitarTodas() {
      this.iaSugestoes.forEach(s => {
        if (!s._rejeitado) s._aceito = true;
      });
    },

    async iaSalvarRegras() {
      // Ensure rules are loaded
      if (!this.rulesLoaded) await this.loadRules();

      const aceitas = this.iaSugestoes.filter(s => s._aceito);
      if (!aceitas.length) return;

      for (const s of aceitas) {
        const tipo = s.tipo_regra || 'cfop';
        const acum = parseInt(s.acumulador);

        if (tipo === 'cfop' && s.cfops && s.cfops.length > 0) {
          // Check if CFOPs already covered by existing rule
          const cfopsNovos = s.cfops.filter(
            c => !this.rules.regras_por_cfop.some(r => r.cfop.includes(c))
          );
          if (cfopsNovos.length > 0) {
            this.rules.regras_por_cfop.push({
              descricao:  s.motivo,
              cfop:       cfopsNovos,
              acumulador: acum,
            });
          }

        } else if (tipo === 'cfop_ncm' && s.cfops && s.ncms) {
          this.rules.regras_por_cfop_ncm.push({
            descricao:  s.motivo,
            cfop:       s.cfops,
            ncm:        s.ncms,
            acumulador: acum,
          });

        } else if ((tipo === 'fornecedor_cfop' || tipo === 'forn_cfop') && s.cnpj && s.cfops) {
          this.rules.regras_por_fornecedor_cfop.push({
            descricao:  s.motivo,
            cnpj:       s.cnpj.replace(/\D/g, ''),
            cfop:       s.cfops,
            acumulador: acum,
          });

        } else if ((tipo === 'fornecedor_ncm' || tipo === 'forn_ncm') && s.cnpj && s.ncms) {
          this.rules.regras_por_fornecedor_ncm.push({
            descricao:  s.motivo,
            cnpj:       s.cnpj.replace(/\D/g, ''),
            ncm:        s.ncms,
            acumulador: acum,
          });

        } else if ((tipo === 'fornecedor_cfop_ncm' || tipo === 'especifica' || tipo === 'especifica_forn') && s.cnpj && s.cfops) {
          const regra = {
            descricao:  s.motivo,
            cnpj:       s.cnpj.replace(/\D/g, ''),
            cfop:       s.cfops,
            acumulador: acum,
          };
          if (s.ncms && s.ncms.length > 0) regra.ncm = s.ncms;
          if (s.codigo_item) regra.codigo_item = [s.codigo_item];
          if (s.razao_social) regra.razao_social_contains = [s.razao_social];
          this.rules.regras_especificas.push(regra);
        }
      }

      await this.saveRules();
      await this.iaRegistrarFeedback('ia_salvar_regras_ui', true);
      this.iaSalvoMsg = `${aceitas.length} regra(s) adicionada(s) e salvas!`;
      setTimeout(() => this.iaSalvoMsg = '', 4000);
      // Clear accepted suggestions
      this.iaSugestoes = this.iaSugestoes.filter(s => !s._aceito);
      // Reload itens_sem_regra from recent
      this._carregarItensIa();
    },

    _carregarItensIa() {
      // Load unmatched items from the most recent processing result
      if (this.recent.length > 0) {
        this.iaItens = this.recent[0].itens_sem_regra || [];
      }
    },

    iaAdicionarManual() {
      if (!this.iaManualCfop.trim()) return;
      this.iaItens.push({
        cfop:         this.iaManualCfop.trim(),
        ncm:          this.iaManualNcm.trim(),
        x_prod:       this.iaManualDesc.trim(),
        cnpj:         '',
        razao_social: '',
      });
      this.iaManualCfop  = '';
      this.iaManualNcm   = '';
      this.iaManualDesc  = '';
    },

    async iaSalvarRegrasEGerarTxt() {
      if (!this.iaClienteContextCnpj) {
        this.iaAviso = 'Selecione um cliente para gerar TXT.';
        return;
      }
      const aceitas = this.iaSugestoes.filter(s => s._aceito);
      this.iaPipelineLoading = true;
      this.iaPipelineResult = null;
      this.iaAviso = '';
      try {
        const r = await fetch('/api/ia/aplicar-gerar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cnpj: this.iaClienteContextCnpj,
            sugestoes: aceitas,
            encoding: this.encoding,
          }),
        }).then(x => x.json());

        if (!r.ok) {
          this.iaAviso = r.erro || 'Falha ao aplicar regras e gerar TXT.';
          return;
        }

        this.iaPipelineResult = r.resultado || null;
        await this.iaRegistrarFeedback('ia_aplicar_gerar', true);
        this.iaSalvoMsg = `${r.regras_adicionadas || 0} regra(s) aplicada(s). TXT gerado com sucesso.`;
        setTimeout(() => this.iaSalvoMsg = '', 5000);
        await this.loadStats();
      } catch (e) {
        this.iaAviso = String(e);
      } finally {
        this.iaPipelineLoading = false;
      }
    },

    async iaGerarRegrasContexto() {
      if (!this.iaClienteContextCnpj) {
        this.iaAviso = 'Selecione e carregue o contexto de um cliente antes de gerar regras.';
        return;
      }
      this.iaGerarRegrasLoading = true;
      this.iaSugestoes = [];
      this.iaModo = null;
      this.iaAviso = '';
      try {
        const r = await fetch('/api/ia/gerar-regras-contexto', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cnpj: this.iaClienteContextCnpj,
            model: this.iaModel,
            contexto_usuario: this.iaContextoLivre,
            instrucoes_usuario: this.iaPromptLivre,
          }),
        }).then(x => x.json());
        if (!r.ok) {
          this.iaAviso = r.erro || 'Erro ao gerar regras.';
          return;
        }
        this.iaSugestoes = (r.sugestoes || []).map(s => ({ ...s, _aceito: false, _rejeitado: false }));
        this.iaModo = r.modo;
        this.iaAviso = r.aviso || '';
        if (r.itens_analisados !== undefined) {
          const msg = `${r.itens_analisados} amostra(s) de XML analisada(s).`;
          this.iaAviso = this.iaAviso ? `${msg} ${this.iaAviso}` : msg;
        }
        if (!this.iaSugestoes.length) {
          this.iaAviso = (this.iaAviso ? this.iaAviso + ' ' : '') + 'Nenhuma sugestão gerada. Tente adicionar itens manualmente.';
        }
      } catch (e) {
        this.iaAviso = 'Erro de conexão: ' + e.message;
      } finally {
        this.iaGerarRegrasLoading = false;
      }
    },

    async iaGerarPromptClassificacao() {
      if (!this.iaClienteContextCnpj) {
        this.iaAviso = 'Selecione um cliente antes de gerar o prompt.';
        return;
      }
      this.iaGerarPromptLoading = true;
      this.iaAviso = '';
      try {
        const r = await fetch('/api/ia/gerar-prompt-classificacao', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cnpj: this.iaClienteContextCnpj,
            contexto_usuario: this.iaContextoLivre,
            instrucoes_usuario: this.iaPromptLivre,
          }),
        }).then(x => x.json());

        if (!r.ok) {
          this.iaAviso = r.erro || 'Erro ao gerar prompt.';
          return;
        }
        this.iaGerarPromptTexto = r.prompt_texto || '';
        this.iaGerarPromptCliente = r.cliente || '';
        this.iaGerarPromptNomeArquivo = r.nome_arquivo || 'prompt_classificacao.txt';
        bootstrap.Modal.getOrCreateInstance(document.getElementById('modalPromptClassificacao')).show();
      } catch (e) {
        this.iaAviso = 'Erro de conexão: ' + e.message;
      } finally {
        this.iaGerarPromptLoading = false;
      }
    },

    iaGerarPromptCopiar() {
      if (!this.iaGerarPromptTexto) return;
      navigator.clipboard.writeText(this.iaGerarPromptTexto).then(() => {
        this.iaSalvoMsg = 'Prompt copiado para a área de transferência!';
        setTimeout(() => this.iaSalvoMsg = '', 3000);
      }).catch(() => {
        // fallback para navegadores sem clipboard API
        const el = document.querySelector('#modalPromptClassificacao textarea');
        if (el) { el.select(); document.execCommand('copy'); }
      });
    },

    iaGerarPromptDownloadUrl() {
      if (!this.iaGerarPromptTexto) return '#';
      const blob = new Blob([this.iaGerarPromptTexto], { type: 'text/plain;charset=utf-8' });
      return URL.createObjectURL(blob);
    },

    async iaRegistrarFeedback(origem = 'ui', aplicarRegras = false) {
      const cnpj = this.iaClienteContextCnpj || this.processClienteCnpj || '';
      if (!cnpj || !this.iaSugestoes.length) return;

      const decisoes = this.iaSugestoes.map(s => ({
        ...s,
        decisao: s._aceito ? 'aceito' : (s._rejeitado ? 'rejeitado' : 'pendente'),
      }));

      try {
        await fetch('/api/ia/feedback', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            cnpj,
            origem,
            aplicar_regras: aplicarRegras,
            decisoes,
            contexto: {
              modo_ia: this.iaModo,
              model: this.iaModel,
              itens_total: this.iaItens.length,
              sugestoes_total: this.iaSugestoes.length,
              timestamp: new Date().toISOString(),
            },
          }),
        });
      } catch (e) {
        // Nao interrompe fluxo principal quando feedback falha.
      }
    },


    // ════════════════════════════════════════════════════════
    // Configurações
    // ════════════════════════════════════════════════════════

    async loadSettings() {
      if (!this.hasPermission('settings.read')) return;
      this.settingsLoading = true;
      this.settingsErr = '';
      try {
        const r = await fetch('/api/settings').then(r => r.json());
        if (r.ok) {
          this.settings = r.settings || { pasta_base_downloads: '', pasta_base_certificados: '' };
          this.settingsFormPastaBase = this.settings.pasta_base_downloads || '';
          this.settingsFormPastaBaseCert = this.settings.pasta_base_certificados || '';
        } else {
          this.settingsErr = r.erro || 'Erro ao carregar configurações.';
        }
      } catch (e) {
        this.settingsErr = e.message;
        console.error('loadSettings:', e);
      } finally {
        this.settingsLoading = false;
      }
    },



    async saveSettings() {
      if (!this.hasPermission('settings.write')) {
        this.settingsErr = 'Acesso negado para alterar configurações.';
        return;
      }
      this.settingsSaving = true;
      this.settingsErr = '';
      const pastaBase = String(this.settingsFormPastaBase || '').trim();
      const pastaBaseCert = String(this.settingsFormPastaBaseCert || '').trim();
      
      if (!pastaBase) {
        this.settingsErr = 'Informe a pasta base para downloads.';
        this.settingsSaving = false;
        return;
      }

      try {
        const r = await fetch('/api/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            pasta_base_downloads: pastaBase,
            pasta_base_certificados: pastaBaseCert,
          }),
        }).then(r => r.json());

        if (r.ok) {
          this.settings = r.settings || {};
          this.settingsFormPastaBase = this.settings.pasta_base_downloads || '';
          this.settingsFormPastaBaseCert = this.settings.pasta_base_certificados || '';
          if (this.settingsFormPastaBaseCert.trim()) {
            this._persistCertAutoBasePath(this.settingsFormPastaBaseCert);
          }
          this.saveMsg = 'Configurações salvas com sucesso.';
          this.saveOk = true;
          setTimeout(() => { this.saveMsg = ''; }, 3000);
        } else {
          this.settingsErr = r.erro || 'Erro ao salvar configurações.';
        }
      } catch (e) {
        this.settingsErr = e.message;
        console.error('saveSettings:', e);
      } finally {
        this.settingsSaving = false;
      }
    },


    // ════════════════════════════════════════════════════════
    // Clientes
    // ════════════════════════════════════════════════════════

    async loadClientes() {
      if (!this.hasPermission('clientes.read')) {
        this.clientes = [];
        return;
      }
      try {
        const r = await fetch('/api/clientes').then(r => r.json());
        this.clientes = r.clientes || [];
      } catch (e) {
        console.error('loadClientes:', e);
      }
    },

    async loadCertificados() {
      if (!this.hasPermission('certificados.manage')) {
        this.certListaTodos = [];
        return;
      }
      try {
        const r = await fetch('/api/certificados/status').then(r => r.json());
        this.certListaTodos = r.certificados || [];
      } catch (e) {
        console.error('loadCertificados:', e);
        this.certListaTodos = [];
      }
    },

    certListaFiltrada() {
      return this.certListaTodos.filter(c => {
        const buscaMatch = !this.certFiltroBusca.trim() || 
          c.cnpj.includes(this.certFiltroBusca) || 
          c.razao_social.toLowerCase().includes(this.certFiltroBusca.toLowerCase());
        
        const statusMatch = this.certFiltroStatus === 'todos' ||
          (this.certFiltroStatus === 'com' && c.tem_certificado) ||
          (this.certFiltroStatus === 'sem' && !c.tem_certificado);
        
        const ativoMatch = this.certFiltroAtivo === 'todos' ||
          (this.certFiltroAtivo === 'ativo' && c.ativo) ||
          (this.certFiltroAtivo === 'inativo' && !c.ativo);
        
        return buscaMatch && statusMatch && ativoMatch;
      });
    },

    certUploadModalAbrir(cnpj = '') {
      this.certUploadCnpj = cnpj || '';
      this.certUploadFile = null;
      this.certUploadSenha = '';
      this.certUploadErro = '';
      this.certUploadSucesso = '';
      this.certUploadEnviando = false;
      this.certAutoBasePath = '';
      this.certAutoLocalFiles = [];
      this.certAutoLocalFolderLabel = '';
      this.certAutoErr = '';
      this.certAutoInfo = '';
      this.certAutoCancelRequested = false;
      this.certAutoStage = '';
      this.certAutoProgressCurrent = 0;
      this.certAutoProgressTotal = 0;
      this.certAutoServerStage = '';
      this.certAutoServerProgress = 0;
      this.certAutoWarnings = [];
      this.certAutoCandidates = [];

        this.loadCertificados().finally(() => {
          const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalUploadCert'));
          modal.show();
        });
    },

    certUploadFileChanged(e) {
      const file = e.target.files?.[0];
      if (file && file.size > 10 * 1024 * 1024) {
        this.certUploadErro = 'Arquivo maior que 10 MB.';
        this.certUploadFile = null;
      } else {
        this.certUploadFile = file || null;
        this.certUploadErro = '';
      }
    },

    certAutoPrepareLocalFolderPick(event) {
      this.certAutoErr = '';

      if (this.certAutoApplying) {
        if (event && typeof event.preventDefault === 'function') event.preventDefault();
        this.certAutoErr = 'Aguarde a importação automática terminar para escolher outra pasta.';
        return;
      }

      if (!(this.$refs && this.$refs.certAutoLocalFolderInput)) {
        if (event && typeof event.preventDefault === 'function') event.preventDefault();
        this.certAutoErr = 'Não foi possível abrir o seletor local neste navegador. Tente atualizar a página.';
        return;
      }

      try {
        // Permite selecionar a mesma pasta novamente e disparar novo change.
        this.$refs.certAutoLocalFolderInput.value = '';
      } catch (e) {
        // Alguns navegadores bloqueiam limpar value; segue com abertura mesmo assim.
      }
    },

    async certAutoPickLocalFolder(event) {
      this.certAutoErr = '';
      this.certAutoPrepareLocalFolderPick(event);
      if (this.certAutoErr) return;

      // Inicia uma nova seleção limpando contexto anterior.
      this.certAutoLocalFiles = [];
      this.certAutoWarnings = [];
      this.certAutoCandidates = [];
      this.certAutoCancelRequested = false;
      this.certAutoScanning = true;
      this.certAutoStage = 'Aguardando seleção da pasta local...';
      this.certAutoProgressCurrent = 0;
      this.certAutoProgressTotal = 0;
      this.certAutoServerStage = 'Aguardando envio para o servidor...';
      this.certAutoServerProgress = 0;

      try {
        if (window && typeof window.showDirectoryPicker === 'function') {
          const dirHandle = await window.showDirectoryPicker({ mode: 'read' });
          const rootName = String((dirHandle && dirHandle.name) || '').trim() || 'Pasta local selecionada';
          this.certAutoLocalFolderLabel = rootName;
          this.certAutoBasePath = '';
          this.certAutoStage = 'Lendo arquivos da pasta selecionada...';
          this.certAutoProgressCurrent = 0;
          this.certAutoProgressTotal = 0;
          this.certAutoServerStage = 'Aguardando envio para o servidor...';
          this.certAutoServerProgress = 0;
          this.certAutoInfo = `Pasta selecionada: ${rootName}. Lendo arquivos...`;
          const picked = await this._readCertAutoDirectoryHandle(dirHandle, rootName);
          await this.certAutoHandleLocalFiles(picked, rootName);
          return;
        }

        this._openLegacyCertFolderPicker();
      } catch (e) {
        if (String(e && e.name) === 'AbortError' || this._isCertAutoCancelledError(e)) {
          this.certAutoScanning = false;
          this.certAutoStage = '';
          this.certAutoServerStage = '';
          this.certAutoServerProgress = 0;
          if (this._isCertAutoCancelledError(e)) {
            this.certAutoInfo = 'Processo cancelado.';
          }
          return;
        }
        try {
          this._openLegacyCertFolderPicker();
        } catch (fallbackErr) {
          this.certAutoErr = `O navegador bloqueou a abertura do seletor local. Tente novamente. (${String(e)})`;
          this.certAutoScanning = false;
          this.certAutoStage = '';
          this.certAutoServerStage = '';
          this.certAutoServerProgress = 0;
        }
      }
    },

    _isCertAutoCancelledError(error) {
      const msg = String(error || '');
      return msg.includes('CERT_AUTO_CANCELLED');
    },

    certAutoCancelProcess() {
      this.certAutoCancelRequested = true;
      this.certAutoStage = 'Cancelando processamento local...';
      this.certAutoServerStage = 'Cancelando...';
      this.certAutoServerProgress = 0;
      this.certAutoInfo = 'Cancelamento solicitado.';
    },

    _openLegacyCertFolderPicker() {
      const input = this.$refs && this.$refs.certAutoLocalFolderInput;
      if (!input) {
        this.certAutoErr = 'Não foi possível abrir o seletor local neste navegador. Tente atualizar a página.';
        return;
      }
      try {
        input.value = '';
      } catch (e) {
        // sem impacto funcional
      }
      if (typeof input.showPicker === 'function') {
        input.showPicker();
      } else {
        input.click();
      }
    },

    _certAutoNormalizeText(value) {
      const raw = String(value || '');
      return raw
        .normalize('NFD')
        .replace(/[\u0300-\u036f]/g, '')
        .replace(/\s+/g, ' ')
        .trim()
        .toLowerCase();
    },

    _certAutoIsRelevantExt(fileName) {
      const name = String(fileName || '').toLowerCase();
      const dotIdx = name.lastIndexOf('.');
      const ext = dotIdx >= 0 ? name.slice(dotIdx) : '';
      return new Set(['.pfx', '.p12', '.txt', '.doc', '.docx']).has(ext);
    },

    _certAutoIsAllowedRelPath(relPath) {
      const clean = String(relPath || '').replace(/\\/g, '/').trim();
      if (!clean) return false;

      const parts = clean.split('/').filter(Boolean);
      if (parts.length < 2) return false;
      if (!this._certAutoIsRelevantExt(parts[parts.length - 1])) return false;

      for (let i = 0; i < parts.length - 1; i += 1) {
        const current = this._certAutoNormalizeText(parts[i]);
        const next = this._certAutoNormalizeText(parts[i + 1] || '');
        const isLegalizacao = current.includes('legalizacao') && current.includes('01');
        const isCertDigital = next.includes('certificado digital') && next.includes('13');
        if (isLegalizacao && isCertDigital) {
          return true;
        }
      }

      return false;
    },

    _certAutoFilenameLooksLikePasswordHint(fileName) {
      const stem = String(fileName || '').toLowerCase();
      return /(?:senha|pass|pwd)/.test(stem);
    },

    _certAutoBundleUploadFiles(entries) {
      const groups = new Map();
      const certExts = new Set(['.pfx', '.p12']);
      const hintExts = new Set(['.txt', '.doc', '.docx']);

      for (const entry of entries || []) {
        const relPath = String(entry?.relPath || '').replace(/\\/g, '/').trim();
        if (!relPath) continue;
        const file = entry?.file;
        if (!file) continue;

        const parts = relPath.split('/').filter(Boolean);
        if (parts.length < 2) continue;
        // Uma empresa pode ter mais de uma variação de "01 - Legalização".
        // Agrupamos toda a árvore da empresa, escolhemos o PFX mais recente e
        // mantemos todos os arquivos auxiliares dessas variações.
        let legalizacaoIndex = -1;
        for (let idx = 0; idx < parts.length - 1; idx += 1) {
          const currentPart = this._certAutoNormalizeText(parts[idx]);
          const nextPart = this._certAutoNormalizeText(parts[idx + 1] || '');
          if (currentPart.includes('legalizacao') && currentPart.includes('01')
              && nextPart.includes('certificado digital') && nextPart.includes('13')) {
            legalizacaoIndex = idx;
            break;
          }
        }
        const folder = legalizacaoIndex >= 1
          ? parts.slice(0, legalizacaoIndex).join('/')
          : parts.slice(0, -1).join('/');
        const filename = String(parts[parts.length - 1] || '').toLowerCase();
        const dotIdx = filename.lastIndexOf('.');
        const ext = dotIdx >= 0 ? filename.slice(dotIdx) : '';
        const current = groups.get(folder) || { cert: null, hints: [] };
        const stamp = Number(file.lastModified || 0);

        if (certExts.has(ext)) {
          if (!current.cert || stamp >= Number(current.cert.file?.lastModified || 0)) {
            current.cert = { file, relPath, stamp };
          }
        } else if (hintExts.has(ext)) {
          // Envia todos os TXT/DOC auxiliares da pasta. O servidor valida cada
          // senha candidata abrindo o PFX e usa apenas a que for compatível.
          current.hints.push({ file, relPath, stamp });
        }

        groups.set(folder, current);
      }

      const out = [];
      for (const group of groups.values()) {
        if (group.cert) {
          out.push({ file: group.cert.file, relPath: group.cert.relPath });
          for (const hint of group.hints.sort((a, b) => b.stamp - a.stamp)) {
            out.push({ file: hint.file, relPath: hint.relPath });
          }
        }
      }

      return out;
    },

    _certAutoLooksLikeLegalizacaoFolder(name) {
      const n = this._certAutoNormalizeText(name);
      return n.includes('legalizacao') && n.includes('01');
    },

    _certAutoLooksLikeCertFolder(name) {
      const n = this._certAutoNormalizeText(name);
      return n.includes('certificado digital') && n.includes('13');
    },

    async _certAutoFindChildDirByCandidates(parentHandle, candidateNames, matcher) {
      for (const name of candidateNames) {
        try {
          return await parentHandle.getDirectoryHandle(name);
        } catch (e) {
          // tenta próximo nome
        }
      }

      for await (const [, entry] of parentHandle.entries()) {
        if (entry.kind !== 'directory') continue;
        if (matcher(entry.name)) {
          return entry;
        }
      }

      return null;
    },

    async _certAutoFindChildDirsByCandidates(parentHandle, candidateNames, matcher) {
      const found = [];
      const seen = new Set();
      const add = (entry) => {
        if (entry && entry.kind === 'directory' && !seen.has(entry.name)) {
          seen.add(entry.name);
          found.push(entry);
        }
      };

      for (const name of candidateNames) {
        try {
          add(await parentHandle.getDirectoryHandle(name));
        } catch (e) {
          // A variação pode não existir; procura pelo nome normalizado abaixo.
        }
      }
      for await (const [, entry] of parentHandle.entries()) {
        if (entry.kind === 'directory' && matcher(entry.name)) add(entry);
      }
      return found;
    },

    async _readCertAutoDirectoryHandle(dirHandle, rootName = '') {
      const out = [];
      const basePrefix = String(rootName || '').trim() || 'Pasta local selecionada';
      const maxRelevantFiles = 8000;
      let seenFiles = 0;
      let keptFiles = 0;
      let limitReached = false;

      const legalizacaoCandidates = [
        '01 - Legalização',
        '01 - Legalizacao',
        '01 - LEGALIZAÇÃO',
        '01 - LEGALIZACAO',
      ];
      const certCandidates = [
        '13 - CERTIFICADO DIGITAL',
        '13 - Certificado Digital',
      ];
      const empresasAtivasCandidates = [
        '03 - EMPRESAS ATIVAS',
        '03 - Empresas Ativas',
      ];

      const collectFromCertFolder = async (handle, prefix = '') => {
        if (this.certAutoCancelRequested) {
          throw new Error('CERT_AUTO_CANCELLED');
        }

        for await (const [, entry] of handle.entries()) {
          if (this.certAutoCancelRequested) {
            throw new Error('CERT_AUTO_CANCELLED');
          }
          if (limitReached) return;

          if (entry.kind === 'file') {
            seenFiles += 1;
            const relPath = prefix ? `${prefix}/${entry.name}` : entry.name;
            if (!this._certAutoIsAllowedRelPath(relPath)) {
              continue;
            }

            const file = await entry.getFile();
            out.push({ file, relPath });
            keptFiles += 1;
            if (keptFiles <= 20 || keptFiles % 100 === 0) {
              this.certAutoStage = `Lendo arquivos relevantes... (${keptFiles})`;
              this.certAutoProgressCurrent = keptFiles;
              this.certAutoProgressTotal = 0;
            }

            if (keptFiles >= maxRelevantFiles) {
              limitReached = true;
              this.certAutoWarnings = [
                ...this.certAutoWarnings,
                `Limite de ${maxRelevantFiles} arquivos relevantes atingido. Refine a pasta para acelerar o processamento.`,
              ];
              return;
            }
            continue;
          }

          if (entry.kind === 'directory') {
            const next = prefix ? `${prefix}/${entry.name}` : entry.name;
            await collectFromCertFolder(entry, next);
          }
        }
      };

      const scanCompanyFolder = async (companyHandle, companyPrefix) => {
        const legalizacaoDirs = await this._certAutoFindChildDirsByCandidates(
          companyHandle,
          legalizacaoCandidates,
          (name) => this._certAutoLooksLikeLegalizacaoFolder(name),
        );
        let found = false;
        for (const legalizacaoDir of legalizacaoDirs) {
          const certDirs = await this._certAutoFindChildDirsByCandidates(
            legalizacaoDir,
            certCandidates,
            (name) => this._certAutoLooksLikeCertFolder(name),
          );
          for (const certDir of certDirs) {
            const certPrefix = `${companyPrefix}/${legalizacaoDir.name}/${certDir.name}`;
            await collectFromCertFolder(certDir, certPrefix);
            found = true;
          }
        }
        return found;
      };

      const walk = async (handle, prefix = '') => {
        if (this.certAutoCancelRequested) {
          throw new Error('CERT_AUTO_CANCELLED');
        }
        for await (const [, entry] of handle.entries()) {
          if (this.certAutoCancelRequested) {
            throw new Error('CERT_AUTO_CANCELLED');
          }
          if (limitReached) return;

          if (entry.kind === 'file') {
            seenFiles += 1;
            const relPath = prefix ? `${prefix}/${entry.name}` : entry.name;
            if (!this._certAutoIsAllowedRelPath(relPath)) {
              if (seenFiles <= 20 || seenFiles % 500 === 0) {
                this.certAutoStage = `Lendo arquivos... ${seenFiles} verificados, ${keptFiles} relevantes`;
                this.certAutoProgressCurrent = keptFiles;
                this.certAutoProgressTotal = 0;
              }
              continue;
            }

            const file = await entry.getFile();
            out.push({ file, relPath });
            keptFiles += 1;
            if (keptFiles <= 20 || keptFiles % 100 === 0) {
              this.certAutoStage = `Lendo arquivos relevantes... (${keptFiles})`;
              this.certAutoProgressCurrent = keptFiles;
              this.certAutoProgressTotal = 0;
            }

            if (keptFiles >= maxRelevantFiles) {
              limitReached = true;
              this.certAutoWarnings = [
                ...this.certAutoWarnings,
                `Limite de ${maxRelevantFiles} arquivos relevantes atingido. Refine a pasta para acelerar o processamento.`,
              ];
              return;
            }
            continue;
          }
          if (entry.kind === 'directory') {
            const next = prefix ? `${prefix}/${entry.name}` : entry.name;
            await walk(entry, next);
          }
        }
      };

      // Fast-path 1: usuário selecionou diretamente a pasta 13 - CERTIFICADO DIGITAL.
      if (this._certAutoLooksLikeCertFolder(dirHandle.name || rootName || '')) {
        await collectFromCertFolder(dirHandle, basePrefix);
        return out;
      }

      // Fast-path 2: usuário selecionou a pasta 01 - Legalização.
      if (this._certAutoLooksLikeLegalizacaoFolder(dirHandle.name || rootName || '')) {
        const certDirs = await this._certAutoFindChildDirsByCandidates(
          dirHandle,
          certCandidates,
          (name) => this._certAutoLooksLikeCertFolder(name),
        );
        if (certDirs.length) {
          for (const certDir of certDirs) {
          await collectFromCertFolder(certDir, `${basePrefix}/${certDir.name}`);
          }
          return out;
        }
      }

      // Fast-path 3: raiz selecionada pode ter "03 - EMPRESAS ATIVAS".
      let empresasRootHandle = dirHandle;
      let empresasPrefix = basePrefix;
      const empresasAtivasDir = await this._certAutoFindChildDirByCandidates(
        dirHandle,
        empresasAtivasCandidates,
        (name) => {
          const n = this._certAutoNormalizeText(name);
          return n.includes('03') && n.includes('empresas ativas');
        },
      );
      if (empresasAtivasDir) {
        empresasRootHandle = empresasAtivasDir;
        empresasPrefix = `${basePrefix}/${empresasAtivasDir.name}`;
      }

      // Tenta primeiro tratar a pasta selecionada como empresa única.
      const selectedAsCompany = await scanCompanyFolder(dirHandle, basePrefix);
      if (selectedAsCompany) {
        return out;
      }

      // Trata cada subpasta imediata como empresa e busca só o caminho alvo.
      let matchedCompanyFolders = 0;
      for await (const [, entry] of empresasRootHandle.entries()) {
        if (this.certAutoCancelRequested) {
          throw new Error('CERT_AUTO_CANCELLED');
        }
        if (entry.kind !== 'directory') continue;
        if (limitReached) break;

        const companyPrefix = `${empresasPrefix}/${entry.name}`;
        const matched = await scanCompanyFolder(entry, companyPrefix);
        if (matched) matchedCompanyFolders += 1;
      }

      // Fallback: se não encontrou estrutura esperada, volta para varredura ampla.
      if (matchedCompanyFolders === 0 && out.length === 0) {
        this.certAutoWarnings = [
          ...this.certAutoWarnings,
          'Estrutura 01 - Legalização/13 - CERTIFICADO DIGITAL não encontrada automaticamente. Aplicando varredura ampla como fallback.',
        ];
        await walk(dirHandle, basePrefix);
      }

      return out;
    },

    async certAutoHandleLocalFiles(filesInput, rootFolderHint = '') {
      this.certAutoErr = '';
      this.certAutoInfo = 'Processando pasta selecionada...';
      this.certAutoWarnings = [];
      this.certAutoCandidates = [];
      this.certAutoStage = 'Processando pasta selecionada...';
      this.certAutoServerStage = 'Aguardando envio para o servidor...';
      this.certAutoServerProgress = 0;

      const normalized = Array.from(filesInput || []).map((item) => {
        if (item && item.file && item.relPath) {
          return { file: item.file, relPath: String(item.relPath || item.file.name || '') };
        }
        const f = item;
        const rel = String((f && f.webkitRelativePath) || (f && f.name) || '').trim();
        return { file: f, relPath: rel };
      }).filter((it) => it.file && it.relPath);

      const filtered = normalized.filter((it) => this._certAutoIsAllowedRelPath(it.relPath));
      const ignoredCount = normalized.length - filtered.length;
      if (ignoredCount > 0) {
        this.certAutoWarnings = [
          ...this.certAutoWarnings,
          `${ignoredCount} arquivo(s) fora de 01 - Legalização/13 - CERTIFICADO DIGITAL foram ignorados para acelerar o envio.`,
        ];
      }

      const bundled = this._certAutoBundleUploadFiles(filtered);
      const reducedCount = filtered.length - bundled.length;
      if (reducedCount > 0) {
        this.certAutoWarnings = [
          ...this.certAutoWarnings,
          `${reducedCount} arquivo(s) redundante(s) foram reduzidos para um certificado e um arquivo de senha por pasta.`,
        ];
      }

      if (!bundled.length) {
        this.certAutoScanning = false;
        this.certAutoErr = 'Nenhum arquivo válido encontrado em 01 - Legalização/13 - CERTIFICADO DIGITAL.';
        this.certAutoStage = '';
        this.certAutoServerStage = '';
        this.certAutoServerProgress = 0;
        return;
      }

      const firstRel = String(bundled[0].relPath || '').trim();
      const inferredRoot = firstRel ? firstRel.split('/')[0] : '';
      const rootFolder = String(rootFolderHint || inferredRoot || 'Pasta local selecionada').trim();
      this.certAutoLocalFolderLabel = rootFolder || 'Pasta local selecionada';
      this.certAutoLocalFiles = bundled;
      this.certAutoBasePath = '';
      this.certAutoProgressCurrent = bundled.length;
      this.certAutoProgressTotal = bundled.length;
      await this.certAutoScanLocal({ autoImport: true });
    },

    async certAutoLocalFolderChanged(event) {
      const files = Array.from(event?.target?.files || []);
      try {
        if (event && event.target) event.target.value = '';
      } catch (e) {
        // sem impacto funcional se não conseguir limpar
      }
      await this.certAutoHandleLocalFiles(files);
    },

    _applyCertAutoScanResult(r) {
      const candidatos = (r.clientes || []).filter(c => c.ja_cadastrado && c.cert_encontrado);
      this.certAutoCandidates = candidatos.map(c => ({ ...c }));
      this.certAutoWarnings = r.avisos || [];
      const semSenha = candidatos.filter(c => !c.cert_senha).length;
      this.certAutoInfo = `${candidatos.length} cliente(s) cadastrados com certificado encontrado. ${semSenha} sem senha detectada (nome/TXT/DOC/DOCX).`;
      return candidatos;
    },

    async certAutoScanLocal(opcoes = {}) {
      const autoImport = !!(opcoes && opcoes.autoImport);
      const files = Array.from(this.certAutoLocalFiles || []);
      if (!files.length) {
        this.certAutoErr = 'Selecione a pasta local para varrer certificados.';
        return;
      }

      const scanId = ++this.certAutoScanId;

      this.certAutoErr = '';
      this.certAutoInfo = '';
      this.certAutoWarnings = [];
      this.certAutoCandidates = [];
      this.certAutoStage = 'Preparando arquivos para envio...';
      this.certAutoProgressCurrent = 0;
      this.certAutoProgressTotal = files.length;
      this.certAutoServerStage = 'Aguardando envio para o servidor...';
      this.certAutoServerProgress = 5;
      this.certAutoScanning = true;
      try {
        const fd = new FormData();
        files.forEach((entry, idx) => {
          if (this.certAutoCancelRequested) {
            throw new Error('CERT_AUTO_CANCELLED');
          }
          const f = entry && entry.file ? entry.file : entry;
          const rel = entry && entry.relPath ? entry.relPath : String((f && f.webkitRelativePath) || (f && f.name) || '');
          if (!f || !f.name) return;
          fd.append('files', f, f.name);
          fd.append('rel_paths', rel);

          const current = idx + 1;
          if (current <= 20 || current % 100 === 0 || current === files.length) {
            this.certAutoStage = `Preparando envio... (${current}/${files.length})`;
            this.certAutoProgressCurrent = current;
            this.certAutoProgressTotal = files.length;
          }
        });

        this.certAutoStage = `Enviando arquivos para varredura... (${files.length})`;
        this.certAutoServerStage = 'Enviando arquivos para o servidor...';
        this.certAutoServerProgress = 20;

        const r = await fetch('/api/clientes/importar/scan-upload', {
          method: 'POST',
          body: fd,
        }).then(x => x.json());

        if (scanId !== this.certAutoScanId) return;

        if (!r.ok) {
          this.certAutoErr = r.erro || 'Erro ao varrer pasta local de certificados.';
          this.certAutoStage = '';
          this.certAutoServerStage = 'Erro no processamento do servidor.';
          this.certAutoServerProgress = 100;
          return;
        }

        this.certAutoStage = 'Analisando certificados e aplicando resultados...';
        this.certAutoServerStage = 'Analisando certificados no servidor...';
        this.certAutoServerProgress = 65;
        const candidatos = this._applyCertAutoScanResult(r);
        if (this.certAutoLocalFolderLabel) {
          this.certAutoInfo = `${this.certAutoInfo} Origem local: ${this.certAutoLocalFolderLabel}.`;
        }

        if (autoImport) {
          const comSenha = candidatos.filter(c => !!String(c.cert_senha || '').trim());
          if (comSenha.length > 0) {
            this.certAutoServerStage = 'Importando certificados com senha detectada...';
            this.certAutoServerProgress = 85;
            this.certAutoInfo += ` Iniciando importação automática de ${comSenha.length} certificado(s) com senha detectada...`;
            await this.certAutoImportar({ somenteComSenha: true });
          }
        }
      } catch (e) {
        if (scanId !== this.certAutoScanId) return;
        if (this._isCertAutoCancelledError(e)) {
          this.certAutoInfo = 'Processo cancelado.';
          this.certAutoErr = '';
          this.certAutoStage = '';
          this.certAutoServerStage = 'Cancelado.';
          this.certAutoServerProgress = 0;
        } else {
          this.certAutoErr = String(e);
          this.certAutoStage = '';
          this.certAutoServerStage = 'Erro no processamento do servidor.';
          this.certAutoServerProgress = 100;
        }
      } finally {
        if (scanId !== this.certAutoScanId) return;
        this.certAutoScanning = false;
        this.certAutoCancelRequested = false;
        if (!this.certAutoErr) {
          this.certAutoStage = '';
          this.certAutoServerStage = 'Processamento concluído.';
          this.certAutoServerProgress = 100;
        }
      }
    },



    async certAutoScan(opcoes = {}) {
      if ((this.certAutoLocalFiles || []).length) {
        await this.certAutoScanLocal(opcoes);
        return;
      }

      if (this.certAutoScanning) {
        this.certAutoErr = 'Aguarde a varredura atual terminar ou escolha uma pasta local para iniciar nova varredura.';
        return;
      }

      this.certAutoErr = 'Use "Escolher pasta local" para varrer certificados neste modal.';
    },

    async certAutoImportar(opcoes = {}) {
      const somenteComSenha = !!(opcoes && opcoes.somenteComSenha);
      const candidatosEnvio = this.certAutoCandidates.filter(c => {
        if (!c.cert_encontrado) return false;
        if (!somenteComSenha) return true;
        return !!String(c.cert_senha || '').trim();
      });
      if (!candidatosEnvio.length) {
        this.certAutoErr = somenteComSenha
          ? 'Nenhum certificado com senha detectada para importar automaticamente.'
          : 'Nenhum certificado encontrado para importar automaticamente.';
        return;
      }

      this.certAutoApplying = true;
      this.certAutoErr = '';
      this.certAutoServerStage = 'Importando certificados no servidor...';
      this.certAutoServerProgress = Math.max(this.certAutoServerProgress, 85);
      try {
        const r = await fetch('/api/clientes/importar/aplicar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            clientes: candidatosEnvio,
            importar_certificados: true,
            atualizar_certificados_existentes: true,
            usar_subpasta_destino: false,
            subpasta_destino: '',
          }),
        }).then(x => x.json());

        if (!r.ok) {
          this.certAutoErr = r.erro || 'Erro ao importar certificados automaticamente.';
          return;
        }

        const atualizados = r.cert_atualizados || 0;
        const importados = r.cert_importados || 0;
        const filiais = r.cert_filiais_atualizadas || 0;
        const falhas = (r.cert_falhas || []).length;
        const ignorados = (r.ignorados || []).length;
        this.certAutoInfo = `${atualizados} certificado(s) atualizados${filiais ? ` (${filiais} filial(is) com certificado da matriz)` : ''}, ${importados} importado(s), ${ignorados} ignorado(s) e ${falhas} falha(s).`;
        this.certAutoWarnings = [
          ...(r.ignorados || []).map(item => `${item.cnpj}: ${item.motivo}.`),
          ...(r.cert_falhas || []).map(item => `${item.cnpj}: ${item.erro}.`),
        ];
        this.certAutoServerStage = 'Importação concluída.';
        this.certAutoServerProgress = 100;
        await this.loadCertificados();
        await this.loadClientes();
      } catch (e) {
        this.certAutoErr = String(e);
        this.certAutoServerStage = 'Erro na importação no servidor.';
        this.certAutoServerProgress = 100;
      } finally {
        this.certAutoApplying = false;
      }
    },

    async certDoUpload() {
      if (!this.certUploadCnpj || !this.certUploadFile) {
        this.certUploadErro = 'Selecione cliente e arquivo.';
        return;
      }

      this.certUploadEnviando = true;
      this.certUploadErro = '';
      this.certUploadSucesso = '';

      try {
        const formData = new FormData();
        formData.append('cert', this.certUploadFile);
        formData.append('senha', this.certUploadSenha || '');

        const r = await fetch(`/api/clientes/${this.certUploadCnpj}/cert`, {
          method: 'POST',
          body: formData,
        }).then(x => x.json());

        if (!r.ok) {
          this.certUploadErro = r.erro || 'Erro ao fazer upload.';
        } else {
          this.certUploadSucesso = `Certificado enviado com sucesso! Válido até ${r.valido_ate || '?'}`;
          await this.loadCertificados();
          setTimeout(() => {
            const modal = bootstrap.Modal.getInstance(document.getElementById('modalUploadCert'));
            modal?.hide();
          }, 2000);
        }
      } catch (e) {
        this.certUploadErro = String(e);
      } finally {
        this.certUploadEnviando = false;
      }
    },

    async certDelete(cnpj) {
      if (!confirm(`Remover certificado de ${cnpj}?`)) return;
      try {
        await fetch(`/api/clientes/${cnpj}/cert`, { method: 'DELETE' });
        await this.loadCertificados();
      } catch (e) {
        console.error('certDelete:', e);
      }
    },

    async loadUsers() {
      if (!this.hasPermission('usuarios.manage')) return;
      this.usersLoading = true;
      this.usersErr = '';
      try {
        const r = await fetch('/api/usuarios').then((res) => res.json());
        if (!r.ok) {
          this.usersErr = r.erro || 'Erro ao carregar usuários.';
          return;
        }
        this.users = r.usuarios || [];
        this.userRoles = r.roles || [];
        this.rolePermissions = r.role_permissions || {};
        this.permissionCatalog = r.permission_catalog || [];
      } catch (e) {
        this.usersErr = String(e);
      } finally {
        this.usersLoading = false;
      }
    },

    userFormPadrao() {
      return {
        id: null,
        username: '',
        password: '',
        role: 'consulta',
        ativo: true,
        permissions: [],
      };
    },

    userModalAbrir(user = null) {
      this.usersErr = '';
      this.usersMsg = '';
      if (user) {
        this.userForm = {
          id: user.id,
          username: user.username || '',
          password: '',
          role: user.role || 'consulta',
          ativo: user.ativo !== false,
          permissions: Array.isArray(user.permissions) ? [...user.permissions] : [],
        };
      } else {
        this.userForm = this.userFormPadrao();
      }
      bootstrap.Modal.getOrCreateInstance(document.getElementById('modalUsuario')).show();
    },

    async saveUser() {
      if (!this.hasPermission('usuarios.manage')) return;
      this.usersErr = '';
      this.usersMsg = '';
      this.userSaving = true;
      try {
        const isEdit = !!this.userForm.id;
        const url = isEdit ? `/api/usuarios/${this.userForm.id}` : '/api/usuarios';
        const method = isEdit ? 'PUT' : 'POST';
        const body = {
          username: String(this.userForm.username || '').trim(),
          role: String(this.userForm.role || 'consulta').trim(),
          ativo: !!this.userForm.ativo,
          permissions: Array.isArray(this.userForm.permissions) ? this.userForm.permissions : [],
        };

        if (this.userForm.password) body.password = this.userForm.password;

        const r = await fetch(url, {
          method,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }).then((res) => res.json());

        if (!r.ok) {
          this.usersErr = r.erro || 'Erro ao salvar usuário.';
          return;
        }

        await this.loadUsers();
        bootstrap.Modal.getInstance(document.getElementById('modalUsuario'))?.hide();
        this.usersMsg = isEdit ? 'Usuário atualizado com sucesso.' : 'Usuário criado com sucesso.';
      } catch (e) {
        this.usersErr = String(e);
      } finally {
        this.userSaving = false;
      }
    },

    async deleteUser(user) {
      if (!this.hasPermission('usuarios.manage')) return;
      if (!user || !user.id) return;
      if (!confirm(`Remover o usuário ${user.username}?`)) return;
      this.usersErr = '';
      this.usersMsg = '';
      try {
        const r = await fetch(`/api/usuarios/${user.id}`, { method: 'DELETE' }).then((res) => res.json());
        if (!r.ok) {
          this.usersErr = r.erro || 'Erro ao remover usuário.';
          return;
        }
        await this.loadUsers();
        this.usersMsg = 'Usuário removido com sucesso.';
      } catch (e) {
        this.usersErr = String(e);
      }
    },

    clientesFiltradosOrdenados() {
      const busca = String(this.clienteFiltroBusca || '').trim().toLowerCase();
      const filtroCert = String(this.clienteFiltroCertificado || 'todos');
      const sortKey = String(this.clienteOrdenarPor || 'razao_social');
      const sortDir = String(this.clienteOrdenarDir || 'asc') === 'desc' ? -1 : 1;

      const filtered = (this.clientes || []).filter((c) => {
        const temCert = !!c.cert_path;
        const certVencido = !!c.cert_expirado || c.cert_status === 'vencido';
        const senhaErrada = !!c.cert_senha_invalida || c.cert_status === 'senha_errada';
        if (filtroCert === 'com' && !temCert) return false;
        if (filtroCert === 'sem' && temCert) return false;
        if (filtroCert === 'vencido' && !certVencido) return false;
        if (filtroCert === 'senha_errada' && !senhaErrada) return false;

        if (!busca) return true;
        const cnae = c.cnae_principal_codigo ? `${c.cnae_principal_codigo} ${c.cnae_principal_descricao || ''}` : '';
        const haystack = [
          c.cnpj || '',
          c.razao_social || '',
          c.uf || '',
          c.tp_amb === '1' ? 'producao' : 'homologacao',
          c.cert_status || '',
          cnae,
        ].join(' ').toLowerCase();
        return haystack.includes(busca);
      });

      const getSortValue = (c) => {
        if (sortKey === 'cnpj') return String(c.cnpj || '');
        if (sortKey === 'cnae') return String(c.cnae_principal_codigo || '');
        if (sortKey === 'uf') return String(c.uf || '');
        if (sortKey === 'tp_amb') return String(c.tp_amb || '');
        if (sortKey === 'certificado') return Number(c.cert_status_score || 0);
        if (sortKey === 'ult_nsu') return Number(String(c.ult_nsu || '0')) || 0;
        if (sortKey === 'ativo') return c.ativo ? 1 : 0;
        return String(c.razao_social || '');
      };

      return filtered.slice().sort((a, b) => {
        const av = getSortValue(a);
        const bv = getSortValue(b);
        if (typeof av === 'number' && typeof bv === 'number') {
          return (av - bv) * sortDir;
        }
        return String(av).localeCompare(String(bv), 'pt-BR', { numeric: true, sensitivity: 'base' }) * sortDir;
      });
    },

    clienteFormAbrir(c) {
      this.clienteErr    = '';
      this.certFileNovo  = null;
      this.certSenhaNovo = '';
      if (this.$refs && this.$refs.certFileNovoInput) {
        this.$refs.certFileNovoInput.value = '';
      }
      if (c) {
        this.clienteForm = {
          id:            c.id,
          cnpj:          c.cnpj,
          razao_social:  c.razao_social || '',
          uf:            c.uf || 'SP',
          municipio:     c.municipio || '',
          cnae_principal_codigo: c.cnae_principal_codigo || '',
          cnae_principal_descricao: c.cnae_principal_descricao || '',
          cnaes_secundarios_texto: Array.isArray(c.cnaes_secundarios)
            ? c.cnaes_secundarios
                .map(x => `${x.codigo || ''}${x.descricao ? ' - ' + x.descricao : ''}`.trim())
                .filter(Boolean)
                .join('\n')
            : '',
          tp_amb:        c.tp_amb || '1',
          pasta_destino: c.pasta_destino || '',
          ativo:         c.ativo !== false,
        };
      } else {
        this.clienteForm = {
          id: null,
          cnpj: '',
          razao_social: '',
          uf: 'SP',
          municipio: '',
          cnae_principal_codigo: '',
          cnae_principal_descricao: '',
          cnaes_secundarios_texto: '',
          tp_amb: '1',
          pasta_destino: '',
          ativo: true,
        };
      }
      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalCliente'));
      modal.show();
    },



    async saveCliente() {
      this.clienteErr    = '';
      this.clienteSaving = true;
      const cnpj = this.clienteForm.cnpj.replace(/\D/g, '');
      try {
        const isEdit = !!this.clienteForm.id;
        const url    = isEdit ? `/api/clientes/${cnpj}` : '/api/clientes';
        const method = isEdit ? 'PUT' : 'POST';
        const cnaes_secundarios = (this.clienteForm.cnaes_secundarios_texto || '')
          .split('\n')
          .map(l => l.trim())
          .filter(Boolean)
          .map(l => {
            const partes = l.split(' - ');
            const codigo = (partes.shift() || '').trim();
            const descricao = partes.join(' - ').trim();
            return { codigo, descricao };
          });

        const body = {
          ...this.clienteForm,
          cnpj,
          cnaes_secundarios,
        };
        const r      = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        const data   = await r.json();
        if (!data.ok) { this.clienteErr = data.erro || 'Erro ao salvar.'; return; }

        // Se selecionou um certificado, faz o upload junto
        if (this.certFileNovo) {
          const fd = new FormData();
          fd.append('cert',  this.certFileNovo);
          fd.append('senha', this.certSenhaNovo);
          const rc = await fetch(`/api/clientes/${cnpj}/cert`, { method: 'POST', body: fd });
          const dc = await rc.json();
          if (!dc.ok) { this.clienteErr = `Cliente salvo, mas erro no certificado: ${dc.erro}`; await this.loadClientes(); return; }
        }

        await this.loadClientes();
        bootstrap.Modal.getInstance(document.getElementById('modalCliente'))?.hide();
      } catch (e) {
        this.clienteErr = String(e);
      } finally {
        this.clienteSaving = false;
      }
    },

    importModalAbrir() {
      this.importBasePath   = '';
      this.importScanning   = false;
      this.importApplying   = false;
      this.importCandidates = [];
      this.importWarnings   = [];
      this.importBaseUsed   = '';
      this.importLocalFolderLabel = '';
      this.importErr        = '';
      this.importInfo       = '';
      this.importCertificados = true;
      this.importUpdateExistingCerts = true;
      this.importUseSubfolder = true;
      this.importSubfolder  = 'XML\\NF-e';
      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalImportClientes'));
      modal.show();
    },


    importPickLocalFolder() {
      if (this.importScanning) return;
      if (this.$refs && this.$refs.importLocalFolderInput) {
        this.$refs.importLocalFolderInput.value = '';
        this.$refs.importLocalFolderInput.click();
      }
    },

    _applyImportScanResult(r) {
      this.importCandidates = (r.clientes || []).map(c => ({ ...c }));
      this.importWarnings = r.avisos || [];
      this.importBaseUsed = r.base_utilizada || '';
      this.importInfo = `${this.importCandidates.length} cliente(s) encontrado(s).`;
    },


    async importScanClientes() {
      if (!this.importBasePath.trim()) return;
      this.importErr = '';
      this.importInfo = '';
      this.importWarnings = [];
      this.importCandidates = [];
      this.importScanning = true;
      try {
        const r = await fetch('/api/clientes/importar/scan', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ base_path: this.importBasePath }),
        }).then(x => x.json());

        if (!r.ok) {
          this.importErr = r.erro || 'Erro ao varrer pastas.';
          return;
        }

        this._applyImportScanResult(r);
      } catch (e) {
        this.importErr = String(e);
      } finally {
        this.importScanning = false;
      }
    },

    async importScanClientesLocal(event) {
      const files = Array.from(event?.target?.files || []);
      if (!files.length) return;

      this.importErr = '';
      this.importInfo = '';
      this.importWarnings = [];
      this.importCandidates = [];
      this.importScanning = true;
      try {
        const fd = new FormData();
        const firstRel = String(files[0].webkitRelativePath || '').trim();
        this.importLocalFolderLabel = firstRel ? firstRel.split('/')[0] : 'Pasta local selecionada';

        files.forEach((f) => {
          if (!f || !f.name) return;
          fd.append('files', f, f.name);
          fd.append('rel_paths', String(f.webkitRelativePath || f.name || ''));
        });

        const r = await fetch('/api/clientes/importar/scan-upload', {
          method: 'POST',
          body: fd,
        }).then(x => x.json());

        if (!r.ok) {
          this.importErr = r.erro || 'Erro ao varrer pasta local.';
          return;
        }

        this._applyImportScanResult(r);
        if (this.importLocalFolderLabel) {
          this.importInfo = `${this.importInfo} Origem local: ${this.importLocalFolderLabel}.`;
        }
      } catch (e) {
        this.importErr = String(e);
      } finally {
        this.importScanning = false;
      }
    },

    importToggleAllCandidatos(v) {
      this.importCandidates.forEach(c => {
        if (!c.ja_cadastrado) c.selecionado = v;
      });
    },

    async importAplicarClientes() {
      const selecionadosNovos = this.importCandidates.filter(c => c.selecionado && !c.ja_cadastrado);
      const existentesParaAtualizar = this.importUpdateExistingCerts
        ? this.importCandidates.filter(c => c.ja_cadastrado && c.cert_encontrado)
        : [];
      const candidatosEnvio = [...selecionadosNovos, ...existentesParaAtualizar];

      if (!candidatosEnvio.length) {
        this.importErr = 'Nenhum cliente novo selecionado ou certificado existente para atualizar.';
        return;
      }

      this.importApplying = true;
      this.importErr = '';
      try {
        const r = await fetch('/api/clientes/importar/aplicar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            clientes: candidatosEnvio,
            importar_certificados: this.importCertificados,
            atualizar_certificados_existentes: this.importUpdateExistingCerts,
            usar_subpasta_destino: this.importUseSubfolder,
            subpasta_destino: this.importSubfolder,
          }),
        }).then(x => x.json());

        if (!r.ok) {
          this.importErr = r.erro || 'Erro ao importar clientes.';
          return;
        }

        const ignorados = (r.ignorados || []).length;
        const certs = (r.cert_importados || 0);
        const certsAtualizados = (r.cert_atualizados || 0);
        this.importInfo = `${r.criados || 0} cliente(s) importado(s). ${ignorados} ignorado(s). Certificados importados: ${certs}. Certificados atualizados em cadastrados: ${certsAtualizados}.`;
        if ((r.cert_falhas || []).length > 0) {
          this.importWarnings = [
            ...this.importWarnings,
            ...r.cert_falhas.map(f => `${f.cnpj}: falha ao copiar certificado (${f.erro}).`),
          ];
        }
        await this.loadClientes();
        this.importCandidates = this.importCandidates.map(c => {
          if (selecionadosNovos.some(s => s.cnpj === c.cnpj)) {
            return { ...c, selecionado: false, ja_cadastrado: true };
          }
          return c;
        });
      } catch (e) {
        this.importErr = String(e);
      } finally {
        this.importApplying = false;
      }
    },

    async deleteCliente(cnpj) {
      if (!confirm(`Remover cliente ${cnpj}?`)) return;
      await fetch(`/api/clientes/${cnpj}`, { method: 'DELETE' });
      await this.loadClientes();
    },

    async limparTodosClientes() {
      if (!confirm('ATENCAO: isso vai apagar todos os clientes cadastrados. Deseja continuar?')) return;
      if (!confirm('Confirme novamente para limpar toda a tabela de clientes.')) return;
      try {
        const r = await fetch('/api/clientes/limpar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ confirmar: true }),
        }).then(x => x.json());

        if (!r.ok) {
          alert(r.erro || 'Falha ao limpar clientes.');
          return;
        }

        this.iaClientesSelecionados = [];
        this.iaClienteContextCnpj = '';
        this.iaClienteContextInfo = null;
        this.iaClienteContextoAuto = '';
        await this.loadClientes();
        alert('Tabela de clientes limpa com sucesso.');
      } catch (e) {
        alert(String(e));
      }
    },

    // ── Certificado ──────────────────────────────────────────

    certModalAbrir(c) {
      this.certCnpj   = c.cnpj;
      this.certFile   = null;
      this.certSenha  = '';
      this.certErr    = '';
      this.certOkMsg  = '';
      this.certInfo   = null;
      this.certTemCert = !!c.cert_path;
      if (this.$refs && this.$refs.certFileInput) {
        this.$refs.certFileInput.value = '';
      }
      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalCert'));
      modal.show();
    },

    async uploadCert() {
      if (!this.certFile) return;
      this.certErr    = '';
      this.certOkMsg  = '';
      this.certSaving = true;
      try {
        const fd = new FormData();
        fd.append('cert',  this.certFile);
        fd.append('senha', this.certSenha);
        const r    = await fetch(`/api/clientes/${this.certCnpj}/cert`, { method: 'POST', body: fd });
        const data = await r.json();
        if (!data.ok) { this.certErr = data.erro || 'Erro ao enviar certificado.'; return; }
        this.certInfo    = { titular: data.titular, valido_ate: data.valido_ate, expirado: data.expirado };
        this.certTemCert = true;
        this.certOkMsg   = `Certificado carregado. Válido até ${data.valido_ate}.`;
        this.certFile    = null;
        if (this.$refs && this.$refs.certFileInput) {
          this.$refs.certFileInput.value = '';
        }
        await this.loadClientes();
      } catch (e) {
        this.certErr = String(e);
      } finally {
        this.certSaving = false;
      }
    },

    async deleteCert() {
      if (!confirm('Remover o certificado digital deste cliente?')) return;
      await fetch(`/api/clientes/${this.certCnpj}/cert`, { method: 'DELETE' });
      this.certTemCert = false;
      this.certOkMsg   = 'Certificado removido.';
      await this.loadClientes();
    },

    // ── Baixar NF-e do SEFAZ ─────────────────────────────────

    baixarModalAbrir(c) {
      this.baixarCnpj   = c.cnpj;
      this.baixarSenha  = '';
      this.baixarModo   = 'continuar';
      this.baixarMesAno = '';
      this.baixarCooldownUntil = String((c && c.sefaz_cooldown_until) || '').trim();
      this.baixarResult = null;
      this.baixandoXml  = false;
      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalBaixar'));
      modal.show();
    },

    async baixarXml() {
      this.baixarResult = null;
      this.baixandoXml  = true;
      try {
        const payload = { cert_senha: this.baixarSenha };
        if (this.baixarModo === 'mes') {
          payload.mes_ano = this.baixarMesAno;
        }
        const r    = await fetch(`/api/clientes/${this.baixarCnpj}/baixar`, {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify(payload),
        });
        this.baixarResult = await r.json();
        if (this.baixarResult && this.baixarResult.cooldown_until) {
          this.baixarCooldownUntil = String(this.baixarResult.cooldown_until || '').trim();
        } else {
          this.baixarCooldownUntil = '';
        }
        await this.loadClientes();
      } catch (e) {
        this.baixarResult = { ok: false, erros: [String(e)] };
      } finally {
        this.baixandoXml = false;
      }
    },

    _cooldownInfoFromIso(isoValue) {
      const raw = String(isoValue || '').trim();
      if (!raw) return { active: false, iso: '', remaining: 0 };
      const dt = new Date(raw);
      if (Number.isNaN(dt.getTime())) return { active: false, iso: raw, remaining: 0 };
      const diffMs = dt.getTime() - Date.now();
      if (diffMs <= 0) return { active: false, iso: raw, remaining: 0 };
      const remaining = Math.max(1, Math.ceil(diffMs / 60000));
      return { active: true, iso: raw, remaining };
    },

    selectedCooldownPreview() {
      const info = this._cooldownInfoFromIso(this.baixarCooldownUntil);
      if (!info.active) return null;
      return {
        ok: false,
        cooldown: true,
        cooldown_until: info.iso,
        cooldown_remaining_minutes: info.remaining,
        notas_baixadas: 0,
        erros: [
          `Consulta temporariamente bloqueada para este CNPJ. Tente novamente em aproximadamente ${info.remaining} minuto(s).`,
        ],
        avisos: [],
        arquivos: [],
      };
    },

    selectedCooldownActive() {
      return this._cooldownInfoFromIso(this.baixarCooldownUntil).active;
    },

    selectedCooldownRemainingText() {
      const info = this._cooldownInfoFromIso(this.baixarCooldownUntil);
      if (!info.active) return '';
      return `${info.remaining} minuto(s)`;
    },

    formatCooldownUntil(isoValue) {
      const raw = String(isoValue || '').trim();
      if (!raw) return '';
      const dt = new Date(raw);
      if (Number.isNaN(dt.getTime())) return raw;
      return dt.toLocaleString('pt-BR');
    },

    cooldownRemainingText(result) {
      const minutos = Number((result && result.cooldown_remaining_minutes) || 0);
      if (!Number.isFinite(minutos) || minutos <= 0) return '';
      return `${minutos} minuto(s)`;
    },

    baixarLoteModalAbrir() {
      this.baixarLoteResult = null;
      this.baixandoXmlLote = false;
      this.baixarLoteJobId = '';
      this.baixarLotePercentual = 0;
      this.baixarLoteTotalClientes = 0;
      this.baixarLoteProcessados = 0;
      this.baixarLoteClienteAtual = null;
      this.baixarLoteModo = 'continuar';
      this.baixarLoteMesAno = '';
      this.baixarLoteEscopo = 'todos';
      this.baixarLoteClientesSelecionados = [];
      const modalEl = document.getElementById('modalBaixarLote');
      const modal = bootstrap.Modal.getOrCreateInstance(modalEl);
      // Garante que fechar o modal sempre libera estado visual de processamento.
      modalEl.addEventListener('hidden.bs.modal', () => {
        this.baixandoXmlLote = false;
        this.baixarLoteJobId = '';
      }, { once: true });
      modal.show();
    },

    _atualizarProgressoLote(job = {}, concluido = false) {
      const totalAtual = Math.max(0, Number(this.baixarLoteTotalClientes || 0));
      const procAtual = Math.max(0, Number(this.baixarLoteProcessados || 0));
      const percAtual = Math.max(0, Number(this.baixarLotePercentual || 0));

      const totalJob = Math.max(0, Number(job.total_clientes || 0));
      const procJob = Math.max(0, Number(job.processados || 0));
      const percJob = Math.max(0, Number(job.percentual || 0));

      const total = Math.max(totalAtual, totalJob);
      const processados = Math.max(procAtual, procJob);

      let percentual = Math.max(percAtual, percJob);
      if (total > 0) {
        const percentualCalculado = Math.floor((processados / total) * 100);
        percentual = Math.max(percentual, percentualCalculado);
      }
      if (concluido) percentual = 100;

      this.baixarLoteTotalClientes = total;
      this.baixarLoteProcessados = processados;
      this.baixarLotePercentual = Math.min(100, percentual);
    },

    async baixarXmlLoteAcompanhar(jobId) {
      const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

      while (this.baixandoXmlLote && this.baixarLoteJobId === jobId) {
        const resp = await fetch(`/api/clientes/baixar-lote/status/${jobId}`);
        const payload = await resp.json();

        if (!resp.ok || !payload || !payload.ok) {
          this.baixarLoteResult = {
            ok: false,
            erro: (payload && payload.erro) || `Falha ao consultar status do lote (HTTP ${resp.status}).`,
            processados: 0,
            resultados: [],
          };
          return;
        }

        const job = payload.job || {};
        this._atualizarProgressoLote(job, false);
        this.baixarLoteClienteAtual = job.cliente_atual || null;

        if (job.status === 'done') {
          this._atualizarProgressoLote(job, true);
          this.baixarLoteResult = {
            ok: !!job.ok,
            processados: Number(job.processados || 0),
            sucessos: Number(job.sucessos || 0),
            falhas: Number(job.falhas || 0),
            cooldowns: Number(job.cooldowns || 0),
            motivos: job.motivos || {},
            total_notas_baixadas: Number(job.total_notas_baixadas || 0),
            ignorados: job.ignorados || [],
            resultados: job.resultados || [],
          };
          return;
        }

        if (job.status === 'error') {
          this.baixarLoteResult = {
            ok: false,
            erro: job.erro || 'O lote foi finalizado com erro interno.',
            processados: Number(job.processados || 0),
            resultados: job.resultados || [],
            ignorados: job.ignorados || [],
          };
          return;
        }

        await wait(1200);
      }
    },

    async baixarXmlLote() {
      if (this.baixandoXmlLote) return;
      if (this.baixarLoteEscopo === 'selecionados' && !this.baixarLoteClientesSelecionados.length) {
        this.baixarLoteResult = {
          ok: false,
          erro: 'Selecione ao menos um cliente para o lote.',
          processados: 0,
          resultados: [],
        };
        return;
      }
      this.baixandoXmlLote = true;
      this.baixarLoteResult = null;
      this.baixarLoteFiltroResultado = 'todos';
      this.baixarLotePercentual = 0;
      this.baixarLoteTotalClientes = 0;
      this.baixarLoteProcessados = 0;
      this.baixarLoteClienteAtual = null;
      try {
        const resp = await fetch('/api/clientes/baixar-lote/iniciar', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            apenas_ativos: true,
            mes_ano: this.baixarLoteModo === 'mes' ? this.baixarLoteMesAno : '',
            escopo: this.baixarLoteEscopo,
            clientes_cnpj: this.baixarLoteEscopo === 'selecionados' ? this.baixarLoteClientesSelecionados : [],
          }),
        });

        const r = await resp.json();
        if (!resp.ok || !r || !r.ok || !r.job_id) {
          this.baixarLoteResult = {
            ok: false,
            erro: (r && r.erro) || `Falha ao iniciar lote (HTTP ${resp.status}).`,
            processados: 0,
            resultados: [],
          };
          return;
        }

        this.baixarLoteJobId = String(r.job_id);
        await this.baixarXmlLoteAcompanhar(this.baixarLoteJobId);

        if (this.baixarLoteResult && (this.baixarLoteResult.processados || 0) > 0) {
          await this.loadClientes();
        }
      } catch (e) {
        this.baixarLoteResult = {
          ok: false,
          erro: 'Falha ao executar o lote. Verifique a conexão e tente novamente.',
          detalhe: String(e),
          processados: 0,
          resultados: [],
        };
      } finally {
        this.baixarLoteJobId = '';
        this.baixandoXmlLote = false;
      }
    },

    baixarLoteClientesElegiveis() {
      return (this.clientes || []).filter((c) => !!c.cert_path && c.ativo !== false);
    },

    baixarLoteSelecionarTodosElegiveis() {
      this.baixarLoteClientesSelecionados = this.baixarLoteClientesElegiveis().map((c) => c.cnpj);
    },

    baixarLoteLimparSelecao() {
      this.baixarLoteClientesSelecionados = [];
    },

    baixarLoteResultadosFiltrados() {
      const resultado = this.baixarLoteResult || {};
      const filtro = String(this.baixarLoteFiltroResultado || 'todos');
      const resultados = Array.isArray(resultado.resultados) ? resultado.resultados : [];

      return resultados.filter((r) => {
        if (filtro === 'ok') return !!r.ok && !r.cooldown;
        if (filtro === 'falhou') return !r.ok && !r.cooldown;
        if (filtro === 'cooldown') return !!r.cooldown;
        return true;
      });
    },

    baixarLoteMotivosResumo() {
      const motivos = (this.baixarLoteResult && this.baixarLoteResult.motivos) || {};
      return Object.entries(motivos)
        .map(([chave, total]) => ({ chave, total: Number(total || 0) }))
        .filter((item) => item.total > 0)
        .sort((a, b) => b.total - a.total || a.chave.localeCompare(b.chave));
    },

    baixarLoteMotivoLabel(chave) {
      const labels = {
        cooldown: 'SEFAZ em cooldown (cStat 656)',
        acesso_negado: 'HTTP 403 – Acesso negado (certificado/ambiente)',
        cert_cpf: 'cStat 472 – CPF do certificado não corresponde',
        certificado: 'Problema com certificado digital',
        senha: 'Senha do certificado ausente/incorreta',
        sefaz: 'Retorno SEFAZ com rejeição/erro',
        timeout: 'Tempo limite/indisponibilidade',
        erro: 'Erro técnico não classificado',
      };
      return labels[String(chave || '').toLowerCase()] || String(chave || 'outros');
    },

    baixarLoteFalhasReais() {
      const resultado = this.baixarLoteResult || {};
      const resultados = Array.isArray(resultado.resultados) ? resultado.resultados : [];
      return resultados.filter((r) => !r.cooldown && !r.ok);
    },

    baixarLoteFalhasReaisTop(limit = 8) {
      return this.baixarLoteFalhasReais().slice(0, Math.max(1, Number(limit || 8)));
    },

    baixarLoteResumoProgresso() {
      const total = Math.max(0, Number(this.baixarLoteTotalClientes || 0));
      const processados = Math.max(0, Number(this.baixarLoteProcessados || 0));
      const percentual = Math.max(0, Math.min(100, Number(this.baixarLotePercentual || 0)));
      return `${processados} de ${total} clientes (${percentual}%)`;
    },

    pastaLabel(pasta) {
      const labels = {
        nfe: 'NF-e completas',
        resumo_nfe: 'Resumos de NF-e',
        evento_resumo: 'Eventos (resumo)',
        evento_processo: 'Eventos (processo completo)',
        outros: 'Outros documentos',
      };
      return labels[pasta] || pasta || 'Sem pasta';
    },

    arquivosBaixadosPorPasta() {
      const arquivos = (this.baixarResult && this.baixarResult.arquivos) || [];
      const grupos = {};
      for (const f of arquivos) {
        const partes = String(f).split('/').filter(Boolean);
        const pasta = partes.length >= 2 ? partes[partes.length - 2] : 'outros';
        if (!grupos[pasta]) grupos[pasta] = [];
        grupos[pasta].push(f);
      }

      const ordem = ['nfe', 'resumo_nfe', 'evento_resumo', 'evento_processo', 'outros'];
      const saida = [];

      for (const pasta of ordem) {
        if (grupos[pasta] && grupos[pasta].length) {
          saida.push({ pasta, label: this.pastaLabel(pasta), arquivos: grupos[pasta] });
          delete grupos[pasta];
        }
      }

      for (const pasta of Object.keys(grupos).sort()) {
        saida.push({ pasta, label: this.pastaLabel(pasta), arquivos: grupos[pasta] });
      }

      return saida;
    },

    // ════════════════════════════════════════════════════════
    // Navigation
    // ════════════════════════════════════════════════════════

    setPage(p) {
      if (!this.authUser) return;
      if (!this.canAccessPage(p)) return;
      this.page = p;
      if (p === 'regras') this.loadRules();
      if (p === 'ia') {
        this.loadIaStatus();
        this.loadClientes();
        this._carregarItensIa();
      }
      if (p === 'clientes') this.loadClientes();
      if (p === 'certificados') this.loadCertificados();
      if (p === 'usuarios') this.loadUsers();
      if (p === 'configuracoes') this.loadSettings();
      if (p === 'processar') {
        this.loadClientes().then(() => {
          if (!this.processClienteCnpj && this.clientes.length === 1) {
            this.processClienteCnpj = this.clientes[0].cnpj;
            return this.aplicarPastaClienteProcesso();
          }
          return null;
        });
      }
    },

    async openFolderBrowser(target, initialPath = '') {
      this.folderBrowserTarget = target;
      this.folderBrowserErr = '';
      this.folderBrowserEntries = [];
      this.folderBrowserCurrentPath = '';
      this.folderBrowserParentPath = '';
      this.folderBrowserInputPath = initialPath || '/';

      const modal = bootstrap.Modal.getOrCreateInstance(document.getElementById('modalFolderBrowser'));
      modal.show();
      await this.loadFolderBrowser(initialPath || '/');
    },

    _setFolderTargetValue(target, chosenPath) {
      switch (target) {
        case 'pastaXml':
          this.pastaXml = chosenPath;
          break;
        case 'settingsFormPastaBase':
          this.settingsFormPastaBase = chosenPath;
          break;
        case 'settingsFormPastaBaseCert':
          this.settingsFormPastaBaseCert = chosenPath;
          break;
        case 'clienteForm.pasta_destino':
          this.clienteForm.pasta_destino = chosenPath;
          break;
        case 'importBasePath':
          this.importBasePath = chosenPath;
          break;
        case 'certAutoBasePath':
          this.certAutoBasePath = chosenPath;
          break;
        default:
          break;
      }
    },

    async chooseFolder(target, initialPath = '') {
      const currentPath = String(initialPath || '').trim();
      try {
        const r = await fetch('/api/utils/pick-folder', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: currentPath }),
        }).then(x => x.json());

        if (r && r.ok && r.pasta) {
          this._setFolderTargetValue(target, String(r.pasta));
          return;
        }

        const erro = String((r && r.erro) || '').toLowerCase();
        // Em cancelamento do seletor nativo, mantém o campo sem alterar.
        if (erro.includes('cancelada')) return;

        // Servidor sem interface gráfica: segue direto para o navegador web
        // de pastas, que funciona em macOS, Windows e Linux.
        if (r && r.headless) {
          this.folderBrowserSuggestions = Array.isArray(r.suggestions) ? r.suggestions : [];
          await this.openFolderBrowser(target, currentPath || '/');
          return;
        }
      } catch (e) {
        // Ignora erro do seletor nativo e usa fallback web.
      }

      // Caminho local do cliente (Windows) ou volume macOS: abre na raiz,
      // pois o servidor pode não enxergar esses caminhos.
      let fallbackPath = currentPath;
      if (this._looksLikeWindowsLocalPath(currentPath) || currentPath.startsWith('/Volumes/')) {
        fallbackPath = '/';
      }

      await this.openFolderBrowser(target, fallbackPath);
    },

    _looksLikeWindowsLocalPath(path) {
      const value = String(path || '').trim();
      return /^[A-Za-z]:[\\/]/.test(value) || value.startsWith('\\\\');
    },

    async loadFolderBrowser(path = '/') {
      this.folderBrowserLoading = true;
      this.folderBrowserErr = '';
      const requestedPath = String(path || '').trim() || '/';
      try {
        const r = await fetch('/api/utils/list-folders', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: requestedPath }),
        }).then(x => x.json());

        if (!r.ok) {
          this.folderBrowserErr = r.erro || 'Erro ao listar pastas do servidor.';
          this.folderBrowserCurrentPath = '';
          this.folderBrowserParentPath = '';
          this.folderBrowserEntries = [];
          this.folderBrowserInputPath = requestedPath;
          if (Array.isArray(r.suggestions)) this.folderBrowserSuggestions = r.suggestions;
          return;
        }

        this.folderBrowserCurrentPath = r.current_path || '/';
        this.folderBrowserParentPath = r.parent_path || '';
        this.folderBrowserEntries = r.dirs || [];
        this.folderBrowserInputPath = this.folderBrowserCurrentPath;
        if (Array.isArray(r.suggestions)) this.folderBrowserSuggestions = r.suggestions;
      } catch (e) {
        this.folderBrowserErr = String(e);
      } finally {
        this.folderBrowserLoading = false;
      }
    },

    async folderBrowserOpenTypedPath() {
      if (!this.folderBrowserInputPath.trim()) return;
      await this.loadFolderBrowser(this.folderBrowserInputPath.trim());
    },

    async folderBrowserGoUp() {
      if (!this.folderBrowserParentPath) return;
      await this.loadFolderBrowser(this.folderBrowserParentPath);
    },

    async folderBrowserGoSuggestion(path) {
      const target = String(path || '').trim();
      if (!target) return;
      await this.loadFolderBrowser(target);
    },

    async folderBrowserOpenEntry(path) {
      await this.loadFolderBrowser(path);
    },

    folderBrowserChoosePath(path) {
      const chosenPath = String(path || '').trim();
      if (!chosenPath) return;

      this._setFolderTargetValue(this.folderBrowserTarget, chosenPath);

      const modal = bootstrap.Modal.getInstance(document.getElementById('modalFolderBrowser'));
      modal?.hide();
    },

    folderBrowserChooseCurrent() {
      const path = this.folderBrowserCurrentPath || this.folderBrowserInputPath;
      this.folderBrowserChoosePath(path);
    },

    setTab(t) {
      this.tab = t;
      if (t === 'json' && this.rules) this.syncRawJson();
    },
  };
}
