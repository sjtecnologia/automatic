-- Schema inicial para uso interno do NF-e -> Dominio
-- Banco: nfe_dominio

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS clientes (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  cnpj VARCHAR(14) NOT NULL UNIQUE,
  razao_social TEXT NOT NULL DEFAULT '',
  uf CHAR(2) NOT NULL DEFAULT 'SP',
  municipio TEXT NOT NULL DEFAULT '',
  -- CNAEs extraídos do Cartão CNPJ (Receita Federal)
  cnae_principal_codigo VARCHAR(12) NOT NULL DEFAULT '',
  cnae_principal_descricao TEXT NOT NULL DEFAULT '',
  cnaes_secundarios JSONB NOT NULL DEFAULT '[]'::JSONB,
  -- Certificado digital
  cert_path TEXT,
  cert_senha TEXT,
  ult_nsu VARCHAR(15) NOT NULL DEFAULT '0',
  tp_amb CHAR(1) NOT NULL DEFAULT '1',
  pasta_destino TEXT,
  ativo BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS cliente_certificados (
  cnpj VARCHAR(14) PRIMARY KEY,
  cert_filename TEXT NOT NULL DEFAULT 'cert.pfx',
  cert_blob_enc BYTEA NOT NULL,
  cert_sha256 VARCHAR(64) NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Índices para consulta por CNAE principal (ex: filtrar clientes por atividade)
CREATE INDEX IF NOT EXISTS idx_clientes_cnae_principal ON clientes (cnae_principal_codigo)
  WHERE cnae_principal_codigo <> '';

-- Migration: adiciona colunas CNAEs em instalações existentes (seguro re-executar)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_name = 'clientes' AND column_name = 'cnae_principal_codigo'
  ) THEN
    ALTER TABLE clientes ADD COLUMN cnae_principal_codigo VARCHAR(12) NOT NULL DEFAULT '';
    ALTER TABLE clientes ADD COLUMN cnae_principal_descricao TEXT NOT NULL DEFAULT '';
    ALTER TABLE clientes ADD COLUMN cnaes_secundarios JSONB NOT NULL DEFAULT '[]'::JSONB;
    CREATE INDEX IF NOT EXISTS idx_clientes_cnae_principal ON clientes (cnae_principal_codigo)
      WHERE cnae_principal_codigo <> '';
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_clientes_ativo ON clientes (ativo);
CREATE INDEX IF NOT EXISTS idx_clientes_tp_amb ON clientes (tp_amb);

CREATE TABLE IF NOT EXISTS regras (
  id SERIAL PRIMARY KEY,
  payload JSONB NOT NULL,
  versao INTEGER NOT NULL DEFAULT 1,
  ativo BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS processamentos (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  uid VARCHAR(32) NOT NULL UNIQUE,
  cliente_cnpj VARCHAR(14),
  total_notas INTEGER NOT NULL DEFAULT 0,
  total_erros INTEGER NOT NULL DEFAULT 0,
  output_txt_path TEXT,
  resultado JSONB,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS downloads_xml_lote (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  finished_at TIMESTAMPTZ,
  mes_ano VARCHAR(7),
  total_clientes INTEGER NOT NULL DEFAULT 0,
  clientes_sucesso INTEGER NOT NULL DEFAULT 0,
  clientes_falha INTEGER NOT NULL DEFAULT 0,
  notas_baixadas INTEGER NOT NULL DEFAULT 0,
  resultado JSONB
);

CREATE TABLE IF NOT EXISTS downloads_xml_lote_item (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  lote_id UUID NOT NULL REFERENCES downloads_xml_lote(id) ON DELETE CASCADE,
  cnpj VARCHAR(14) NOT NULL,
  ok BOOLEAN NOT NULL DEFAULT FALSE,
  notas_baixadas INTEGER NOT NULL DEFAULT 0,
  cooldown BOOLEAN NOT NULL DEFAULT FALSE,
  ult_nsu VARCHAR(15),
  erros JSONB,
  avisos JSONB,
  arquivos JSONB,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_download_lote_item_lote ON downloads_xml_lote_item (lote_id);
CREATE INDEX IF NOT EXISTS idx_download_lote_item_cnpj ON downloads_xml_lote_item (cnpj);

CREATE TABLE IF NOT EXISTS ia_feedback_decisoes (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  cliente_cnpj VARCHAR(14) NOT NULL,
  origem VARCHAR(40) NOT NULL DEFAULT 'ui',
  decisao VARCHAR(20) NOT NULL,
  usuario_id VARCHAR(64),
  usuario_nome TEXT,
  item_indice INTEGER,
  acumulador_sugerido INTEGER,
  tipo_regra VARCHAR(40),
  confianca VARCHAR(20),
  cfop VARCHAR(10),
  ncm VARCHAR(20),
  fornecedor_cnpj VARCHAR(14),
  fornecedor_razao TEXT,
  produto TEXT,
  motivo TEXT,
  payload JSONB NOT NULL DEFAULT '{}'::JSONB
);

CREATE INDEX IF NOT EXISTS idx_ia_feedback_cnpj_created
  ON ia_feedback_decisoes (cliente_cnpj, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ia_feedback_created
  ON ia_feedback_decisoes (created_at DESC);

-- ---------------------------------------------------------------------------
-- Cadastro oficial de acumuladores e matriz de regras fiscais.
--
-- Hoje a fonte de verdade em produção é o arquivo idempotente
-- config/acumuladores_oficiais.json (ver src/seed_acumuladores.py e
-- src/acumuladores_catalog.py). As tabelas abaixo seguem o mesmo padrão já
-- adotado pela tabela `regras` (JSONB versionado) e ficam disponíveis para
-- uma futura migração completa para persistência em banco, sem exigir
-- alteração de schema quando isso ocorrer.
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS acumuladores_oficiais (
  codigo INTEGER PRIMARY KEY,
  descricao TEXT NOT NULL DEFAULT '',
  grupo_cfop JSONB NOT NULL DEFAULT '[]'::JSONB,
  tipo VARCHAR(20) NOT NULL,
  ativo BOOLEAN NOT NULL DEFAULT TRUE,
  substituido_por INTEGER,
  origem TEXT NOT NULL DEFAULT '',
  atualizado_em DATE NOT NULL DEFAULT CURRENT_DATE,
  CONSTRAINT chk_acumuladores_oficiais_codigo_positivo CHECK (codigo > 0),
  CONSTRAINT chk_acumuladores_oficiais_tipo CHECK (
    tipo IN ('mercadoria', 'ST', 'despesa', 'uso_consumo', 'ativo', 'transferencia', 'servico_tomado')
  )
);

CREATE INDEX IF NOT EXISTS idx_acumuladores_oficiais_tipo ON acumuladores_oficiais (tipo);
CREATE INDEX IF NOT EXISTS idx_acumuladores_oficiais_ativo ON acumuladores_oficiais (ativo);

CREATE TABLE IF NOT EXISTS rotas_transferencia (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_cnpj VARCHAR(14) NOT NULL,
  cnpj_origem VARCHAR(14) NOT NULL,
  cnpj_destino VARCHAR(14) NOT NULL,
  cfop_entrada VARCHAR(4) NOT NULL,
  acumulador INTEGER NOT NULL,
  ativo BOOLEAN NOT NULL DEFAULT TRUE,
  motivo TEXT NOT NULL,
  usuario TEXT NOT NULL,
  criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (empresa_cnpj, cnpj_origem, cnpj_destino, cfop_entrada)
);

CREATE INDEX IF NOT EXISTS idx_rotas_transferencia_empresa ON rotas_transferencia (empresa_cnpj);

CREATE TABLE IF NOT EXISTS regras_fiscais_matriz (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  empresa_cnpj VARCHAR(14),
  fornecedor_cnpj VARCHAR(14),
  cnpj_origem VARCHAR(14),
  cnpj_destino VARCHAR(14),
  cfop_xml VARCHAR(4),
  cfop_entrada VARCHAR(4),
  cst_csosn VARCHAR(4),
  ncm VARCHAR(8),
  produto_padrao TEXT,
  finalidade VARCHAR(30),
  regime_tributario VARCHAR(30),
  acumulador INTEGER NOT NULL,
  prioridade INTEGER NOT NULL DEFAULT 100,
  ativo BOOLEAN NOT NULL DEFAULT TRUE,
  exige_revisao BOOLEAN NOT NULL DEFAULT FALSE,
  motivo TEXT NOT NULL,
  usuario_criador TEXT NOT NULL,
  criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_regras_fiscais_matriz_empresa ON regras_fiscais_matriz (empresa_cnpj);
CREATE INDEX IF NOT EXISTS idx_regras_fiscais_matriz_prioridade ON regras_fiscais_matriz (prioridade);

CREATE TABLE IF NOT EXISTS ajustes_manuais_auditoria (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  cliente_cnpj VARCHAR(14) NOT NULL,
  n_nf TEXT,
  item_indice INTEGER,
  acumulador_anterior INTEGER,
  acumulador_novo INTEGER NOT NULL,
  escopo_regra VARCHAR(30) NOT NULL DEFAULT 'somente_item',
  motivo TEXT NOT NULL,
  usuario TEXT NOT NULL,
  criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ajustes_manuais_cliente ON ajustes_manuais_auditoria (cliente_cnpj, criado_em DESC);
