-- La tabla public.comandos ya existía antes de las migraciones que la declaran con
-- ON DELETE CASCADE (CREATE TABLE IF NOT EXISTS no la modificó). Sin la cascada,
-- desvincular una cuna con comandos pendientes falla (RF27).
ALTER TABLE public.comandos
    DROP CONSTRAINT IF EXISTS comandos_cuna_id_fkey;

ALTER TABLE public.comandos
    ADD CONSTRAINT comandos_cuna_id_fkey
    FOREIGN KEY (cuna_id) REFERENCES public.cunas(id) ON DELETE CASCADE;
