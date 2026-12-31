-- Attention-schema slices. INSERT is impala_fdw kudu_scan.
-- Iceberg gaius.aperture.schema is the copy Foundry reads.
-- The Kudu tablet is created by signals_kudu_create, not by Impala DDL.

CREATE FOREIGN TABLE IF NOT EXISTS aperture_schema_tier0 (
  epoch_hour integer,
  ts_ns bigint,
  individual_iri text,
  class_iri text,
  relation_iri text,
  object_iri text,
  valid_from text,
  valid_to text,
  source_slice_id text,
  buffer text,
  proof_count integer,
  hermit text,
  manchester text,
  narrative text,
  salience double precision,
  prev_path text,
  next_path text
) SERVER impala_kudu_srv OPTIONS (
  database 'signals_dataproducts', "table" 'aperture_schema_tier0',
  kudu_table 'impala::signals_dataproducts.aperture_schema_tier0', access 'kudu_scan');
