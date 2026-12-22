-- The schema a deployed database has at Alembic revision d9553d63ba7d: the tables create_all made from the models at
-- commit d9330a59, the last commit where d9553d63ba7d was the head. No migration creates users or ifc_models, so the
-- chain cannot run from an empty database; CI loads this, stamps d9553d63ba7d and upgrades to head, as the README
-- tells deployments to do. Generated with pg_dump --schema-only --no-owner --no-privileges (PostgreSQL 15). Do not
-- regenerate it from newer models: it stands for databases that already exist.
--
-- PostgreSQL database dump
--


-- Dumped from database version 15.20
-- Dumped by pg_dump version 15.20

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: check_results; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.check_results (
    id character varying NOT NULL,
    ifc_model_id character varying NOT NULL,
    ids_id character varying NOT NULL,
    task_id character varying,
    result_key character varying,
    result_json character varying,
    status character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);


--
-- Name: ids_files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ids_files (
    id character varying NOT NULL,
    filename character varying NOT NULL,
    s3_key character varying NOT NULL,
    user_id character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);


--
-- Name: ifc_entities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ifc_entities (
    global_id character varying NOT NULL,
    id character varying NOT NULL,
    model_id character varying NOT NULL,
    parent_id character varying,
    type character varying NOT NULL,
    name character varying,
    attributes json DEFAULT '{}'::json NOT NULL
);


--
-- Name: ifc_models; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ifc_models (
    id character varying NOT NULL,
    filename character varying NOT NULL,
    s3_key character varying NOT NULL,
    user_id character varying NOT NULL,
    processed boolean NOT NULL,
    task_id character varying,
    result_key character varying,
    processing_status character varying NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);


--
-- Name: ifc_properties; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ifc_properties (
    id character varying NOT NULL,
    entity_id character varying NOT NULL,
    property_set_name character varying NOT NULL,
    property_name character varying NOT NULL,
    value character varying NOT NULL,
    value_type character varying NOT NULL
);


--
-- Name: ifc_quantities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ifc_quantities (
    id character varying NOT NULL,
    entity_id character varying NOT NULL,
    quantity_set_name character varying NOT NULL,
    quantity_name character varying NOT NULL,
    value character varying NOT NULL,
    value_type character varying NOT NULL
);


--
-- Name: storage_usage; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.storage_usage (
    scope character varying NOT NULL,
    used_bytes bigint NOT NULL,
    object_count bigint NOT NULL,
    updated_at timestamp with time zone,
    last_reconciled_at timestamp with time zone
);


--
-- Name: storage_usage_prefix; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.storage_usage_prefix (
    prefix character varying NOT NULL,
    used_bytes bigint NOT NULL,
    object_count bigint NOT NULL
);


--
-- Name: storage_usage_user; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.storage_usage_user (
    user_id character varying NOT NULL,
    used_bytes bigint NOT NULL,
    object_count bigint NOT NULL,
    updated_at timestamp with time zone
);


--
-- Name: user_activity; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_activity (
    user_id character varying NOT NULL,
    last_seen_at timestamp with time zone NOT NULL
);


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id character varying NOT NULL,
    authentik_sub character varying NOT NULL,
    username character varying NOT NULL,
    email character varying NOT NULL,
    is_active boolean NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);


--
-- Name: check_results check_results_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.check_results
    ADD CONSTRAINT check_results_pkey PRIMARY KEY (id);


--
-- Name: ids_files ids_files_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ids_files
    ADD CONSTRAINT ids_files_pkey PRIMARY KEY (id);


--
-- Name: ifc_entities ifc_entities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_entities
    ADD CONSTRAINT ifc_entities_pkey PRIMARY KEY (global_id);


--
-- Name: ifc_models ifc_models_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_models
    ADD CONSTRAINT ifc_models_pkey PRIMARY KEY (id);


--
-- Name: ifc_properties ifc_properties_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_properties
    ADD CONSTRAINT ifc_properties_pkey PRIMARY KEY (id);


--
-- Name: ifc_quantities ifc_quantities_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_quantities
    ADD CONSTRAINT ifc_quantities_pkey PRIMARY KEY (id);


--
-- Name: storage_usage storage_usage_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.storage_usage
    ADD CONSTRAINT storage_usage_pkey PRIMARY KEY (scope);


--
-- Name: storage_usage_prefix storage_usage_prefix_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.storage_usage_prefix
    ADD CONSTRAINT storage_usage_prefix_pkey PRIMARY KEY (prefix);


--
-- Name: storage_usage_user storage_usage_user_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.storage_usage_user
    ADD CONSTRAINT storage_usage_user_pkey PRIMARY KEY (user_id);


--
-- Name: ifc_entities uq_ifcentity_id_model_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_entities
    ADD CONSTRAINT uq_ifcentity_id_model_id UNIQUE (id, model_id);


--
-- Name: user_activity user_activity_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_activity
    ADD CONSTRAINT user_activity_pkey PRIMARY KEY (user_id);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: users users_username_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_username_key UNIQUE (username);


--
-- Name: ix_ifc_entities_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_entities_id ON public.ifc_entities USING btree (id);


--
-- Name: ix_ifc_entities_model_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_entities_model_id ON public.ifc_entities USING btree (model_id);


--
-- Name: ix_ifc_entities_parent_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_entities_parent_id ON public.ifc_entities USING btree (parent_id);


--
-- Name: ix_ifc_entities_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_entities_type ON public.ifc_entities USING btree (type);


--
-- Name: ix_ifc_properties_entity_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_properties_entity_id ON public.ifc_properties USING btree (entity_id);


--
-- Name: ix_ifc_properties_property_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_properties_property_name ON public.ifc_properties USING btree (property_name);


--
-- Name: ix_ifc_properties_property_set_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_properties_property_set_name ON public.ifc_properties USING btree (property_set_name);


--
-- Name: ix_ifc_quantities_entity_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_quantities_entity_id ON public.ifc_quantities USING btree (entity_id);


--
-- Name: ix_ifc_quantities_quantity_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_quantities_quantity_name ON public.ifc_quantities USING btree (quantity_name);


--
-- Name: ix_ifc_quantities_quantity_set_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ifc_quantities_quantity_set_name ON public.ifc_quantities USING btree (quantity_set_name);


--
-- Name: ix_users_authentik_sub; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX ix_users_authentik_sub ON public.users USING btree (authentik_sub);


--
-- Name: check_results check_results_ids_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.check_results
    ADD CONSTRAINT check_results_ids_id_fkey FOREIGN KEY (ids_id) REFERENCES public.ids_files(id);


--
-- Name: check_results check_results_ifc_model_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.check_results
    ADD CONSTRAINT check_results_ifc_model_id_fkey FOREIGN KEY (ifc_model_id) REFERENCES public.ifc_models(id) ON DELETE CASCADE;


--
-- Name: ifc_entities ifc_entities_model_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_entities
    ADD CONSTRAINT ifc_entities_model_id_fkey FOREIGN KEY (model_id) REFERENCES public.ifc_models(id) ON DELETE CASCADE;


--
-- Name: ifc_entities ifc_entities_parent_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_entities
    ADD CONSTRAINT ifc_entities_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES public.ifc_entities(global_id) ON DELETE CASCADE;


--
-- Name: ifc_properties ifc_properties_entity_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_properties
    ADD CONSTRAINT ifc_properties_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES public.ifc_entities(global_id) ON DELETE CASCADE;


--
-- Name: ifc_quantities ifc_quantities_entity_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ifc_quantities
    ADD CONSTRAINT ifc_quantities_entity_id_fkey FOREIGN KEY (entity_id) REFERENCES public.ifc_entities(global_id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--


