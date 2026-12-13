-- One-off cleanup for databases created before SOP search moved to Qdrant and the KG to Neo4j. Idempotent.
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='embedding_cache' AND column_name='embedding'
             AND udt_name='vector') THEN
    DROP TABLE embedding_cache;
  END IF;
END $$;
DROP TABLE IF EXISTS sop_xref, sop_chunk, sop_table, sop_section, sop_document,
                     kg_approval_rule, kg_doc_requirement, kg_state CASCADE;
