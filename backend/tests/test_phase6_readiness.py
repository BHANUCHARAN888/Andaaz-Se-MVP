"""Pipeline ordering, guest isolation, persistence and response-safety checks."""
from pathlib import Path
from uuid import UUID
from types import SimpleNamespace
import pytest
import asyncio
from fastapi import HTTPException, Request
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker
from httpx import ASGITransport, AsyncClient
from app.core.config import Settings
from app.database.base import Base
from app.models import (Guest, Upload, Job, Transcript, VisualAnalysis, RecipeGeneration,
                        PipelineRun, Recipe, RecipeStep, Evidence)
from app.api.routes.pipelines import start_pipeline, get_pipeline
from app.api.routes.recipes import list_recipes, get_recipe, delete_recipe
from app.api.routes.guests import create_guest, get_guest
from app.schemas.pipeline import PipelineRequest
from app.schemas.guest import GuestCreate
from app.workers import pipeline as pipeline_worker
from app.schemas.recipe import RecipeRead
from app.api.routes.jobs import create_job, _job_response
from app.schemas.job import JobCreate
from app.main import create_app

class QueueRecorder:
    def __init__(self): self.calls=[]
    def submit(self,*args): self.calls.append(args)
    def shutdown(self,*args,**kwargs): pass

def database(tmp_path: Path, *, completed_inputs=False):
    db_path=tmp_path/"phase6.sqlite"
    engine=create_engine(f"sqlite:///{db_path}",connect_args={"check_same_thread":False})
    Base.metadata.create_all(engine)
    factory=sessionmaker(bind=engine,expire_on_commit=False)
    with factory() as db:
        first=Guest(display_name="Family"); second=Guest(display_name="Other family")
        db.add_all([first,second]); db.flush()
        upload=Upload(guest_id=first.id,filename="halwa.mp4",content_type="video/mp4",size_bytes=10,storage_path=str(tmp_path/"halwa.mp4")); db.add(upload); db.flush()
        job=Job(upload_id=upload.id,status="completed",result={"audio_path":str(tmp_path/"audio.wav"),"frames":[{"timestamp_seconds":2.5,"path":str(tmp_path/"frame.jpg")}]}); db.add(job); db.flush()
        if completed_inputs:
            db.add(Transcript(job_id=job.id,status="completed",text="thoda sa",segments=[{"text":"thoda sa","start_seconds":2.25}]))
            db.add(VisualAnalysis(job_id=job.id,status="completed",model_id="mock",observations=[{"timestamp_seconds":2.5,"observation":{"action":"stirring","visible_ingredients":["carrot"],"visual_state":"glossy","visual_evidence":["glossy carrot"],"confidence":.8}}]))
            db.flush()
        run=PipelineRun(job_id=job.id,status="queued",stage="queued"); db.add(run); db.commit()
        ids={"guest":first.public_id,"guest_pk":first.id,"other_guest":second.public_id,"other_guest_pk":second.id,"upload":upload.id,"job":job.id,"run":run.id}
    return engine,factory,ids,db_path

def save_status(factory, model, record_id, status, **values):
    with factory() as db:
        row=db.get(model,record_id); row.status=status
        for key,value in values.items(): setattr(row,key,value)
        db.commit()

def test_pipeline_orders_stages_and_persists_recipe_without_repeating_completed_work(tmp_path,monkeypatch):
    engine,factory,ids,_=database(tmp_path)
    order=[]
    def transcribe(record_id,session_factory,settings):
        order.append("transcription"); save_status(factory,Transcript,record_id,"completed",segments=[{"text":"thoda sa","start_seconds":2.25}])
    def visual(record_id,session_factory,settings):
        order.append("visual_analysis"); save_status(factory,VisualAnalysis,record_id,"completed",observations=[{"timestamp_seconds":2.5,"observation":{"action":"stirring","visible_ingredients":["carrot"],"visual_state":"glossy","visual_evidence":["glossy carrot"],"confidence":.8}}])
    def generate(record_id,session_factory,settings):
        order.append("recipe_generation")
        with factory() as db:
            run=db.get(RecipeGeneration,record_id); run.status="completed"
            db.add(Recipe(job_id=ids["job"],guest_id=ids["guest_pk"],title="Gajar ka halwa",ingredients=[{"name":"carrot","quantity_text":"Ask the cook","quantity_known":False}],steps=[RecipeStep(position=1,instruction="Stir until glossy.",timestamp_seconds=2.5,evidence=[Evidence(evidence_type="visual",content="glossy carrot",timestamp_seconds=2.5,source_reference="visual:0")])]))
            db.commit()
    monkeypatch.setattr(pipeline_worker,"run_transcription",transcribe)
    monkeypatch.setattr(pipeline_worker,"run_visual_analysis",visual)
    monkeypatch.setattr(pipeline_worker,"run_recipe_generation",generate)
    pipeline_worker.run_pipeline(ids["run"],factory,Settings())
    assert order==["transcription","visual_analysis","recipe_generation"]
    with factory() as db:
        run=db.get(PipelineRun,ids["run"]); recipe=db.query(Recipe).filter_by(job_id=ids["job"]).one()
        assert run.status=="completed" and run.stage=="completed"
        assert recipe.guest_id==ids["guest_pk"] and recipe.steps[0].evidence[0].source_reference=="visual:0"
    pipeline_worker.run_pipeline(ids["run"],factory,Settings())
    assert len(order)==3
    engine.dispose()

def test_pipeline_stops_at_failure_and_retry_reuses_successful_prerequisites(tmp_path,monkeypatch):
    engine,factory,ids,_=database(tmp_path)
    calls=[]
    def transcribe(record_id,session_factory,settings):
        calls.append("transcription")
        save_status(factory,Transcript,record_id,"failed",error_details="temporary issue")
    def visual(record_id,session_factory,settings):
        calls.append("visual_analysis")
        save_status(factory,VisualAnalysis,record_id,"completed",observations=[{"timestamp_seconds":1,"observation":{"action":"stirring","visible_ingredients":["carrot"],"visual_state":"ready","visual_evidence":["carrot"],"confidence":.7}}])
    def generate(record_id,session_factory,settings):
        calls.append("recipe_generation"); save_status(factory,RecipeGeneration,record_id,"completed")
        with factory() as db:
            db.add(Recipe(job_id=ids["job"],guest_id=ids["guest_pk"],title="Generated",ingredients=[],steps=[RecipeStep(position=1,instruction="Evidence-backed step.")]))
            db.commit()
    monkeypatch.setattr(pipeline_worker,"run_transcription",transcribe)
    monkeypatch.setattr(pipeline_worker,"run_visual_analysis",visual)
    monkeypatch.setattr(pipeline_worker,"run_recipe_generation",generate)
    pipeline_worker.run_pipeline(ids["run"],factory,Settings())
    with factory() as db:
        run=db.get(PipelineRun,ids["run"])
        assert run.status=="failed" and run.failed_stage=="transcription"
        run.status="queued"; run.stage="queued"; db.commit()
    def transcribe_ok(record_id,session_factory,settings):
        calls.append("transcription-retry"); save_status(factory,Transcript,record_id,"completed",segments=[{"text":"carrot","start_seconds":0.0}])
    monkeypatch.setattr(pipeline_worker,"run_transcription",transcribe_ok)
    pipeline_worker.run_pipeline(ids["run"],factory,Settings())
    assert calls==["transcription","transcription-retry","visual_analysis","recipe_generation"]
    with factory() as db: assert db.get(PipelineRun,ids["run"]).status=="completed"
    engine.dispose()

def test_pipeline_reuses_existing_recipe_without_calling_strands_again(tmp_path,monkeypatch):
    engine,factory,ids,_=database(tmp_path,completed_inputs=True)
    with factory() as db:
        db.add(Recipe(job_id=ids["job"],guest_id=ids["guest_pk"],title="Already saved",ingredients=[],steps=[RecipeStep(position=1,instruction="Existing grounded step.")]))
        db.commit()
    def unexpected(*args): raise AssertionError("completed recipe must be reused")
    monkeypatch.setattr(pipeline_worker,"run_transcription",unexpected)
    monkeypatch.setattr(pipeline_worker,"run_visual_analysis",unexpected)
    monkeypatch.setattr(pipeline_worker,"run_recipe_generation",unexpected)
    pipeline_worker.run_pipeline(ids["run"],factory,Settings())
    with factory() as db:
        assert db.get(PipelineRun,ids["run"]).status=="completed"
        assert db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one_or_none() is None
    engine.dispose()

@pytest.mark.parametrize("failed_stage",["transcription","visual_analysis","recipe_generation"])
def test_pipeline_marks_failure_at_each_downstream_stage_and_stops(tmp_path,monkeypatch,failed_stage):
    engine,factory,ids,_=database(tmp_path)
    calls=[]
    def run_stage(stage, model, record_id, **values):
        calls.append(stage)
        save_status(factory,model,record_id,"failed" if stage==failed_stage else "completed",**values)
    def transcribe(record_id,session_factory,settings): run_stage("transcription",Transcript,record_id,segments=[{"text":"carrot","start_seconds":1.0}])
    def visual(record_id,session_factory,settings): run_stage("visual_analysis",VisualAnalysis,record_id,observations=[{"timestamp_seconds":1,"observation":{"action":"stirring","visible_ingredients":["carrot"],"visual_state":"ready","visual_evidence":["carrot"]}}])
    def generate(record_id,session_factory,settings):
        run_stage("recipe_generation",RecipeGeneration,record_id)
        if failed_stage!="recipe_generation":
            with factory() as db:
                db.add(Recipe(job_id=ids["job"],guest_id=ids["guest_pk"],title="Generated",ingredients=[],steps=[RecipeStep(position=1,instruction="Grounded step.")]))
                db.commit()
    monkeypatch.setattr(pipeline_worker,"run_transcription",transcribe)
    monkeypatch.setattr(pipeline_worker,"run_visual_analysis",visual)
    monkeypatch.setattr(pipeline_worker,"run_recipe_generation",generate)
    pipeline_worker.run_pipeline(ids["run"],factory,Settings())
    expected=["transcription","visual_analysis","recipe_generation"][:["transcription","visual_analysis","recipe_generation"].index(failed_stage)+1]
    assert calls==expected
    with factory() as db:
        run=db.get(PipelineRun,ids["run"])
        assert run.status=="failed" and run.failed_stage==failed_stage
    engine.dispose()

def test_pipeline_api_validates_guest_deduplicates_and_hides_owner_from_other_guest(tmp_path):
    engine,factory,ids,_=database(tmp_path,completed_inputs=True)
    queue=QueueRecorder(); app=SimpleNamespace(state=SimpleNamespace(executor=queue,session_factory=factory,settings=Settings(aws_region="ap-south-1")))
    request=Request({"type":"http","method":"POST","path":"/api/jobs/test/pipeline","headers":[],"app":app})
    guest_token=UUID(ids["guest"]); other_token=UUID(ids["other_guest"])
    with factory() as db:
        db.delete(db.get(PipelineRun,ids["run"])); db.commit()
        first=start_pipeline(ids["job"],PipelineRequest(guest_id=ids["guest"]),request,db)
        again=start_pipeline(ids["job"],PipelineRequest(guest_id=ids["guest"]),request,db)
        assert first["id"]==again["id"] and len(queue.calls)==1
        assert get_pipeline(ids["job"],guest_token,db)["status"]=="queued"
        with pytest.raises(HTTPException) as error:
            get_pipeline(ids["job"],other_token,db)
        assert error.value.status_code==404
        with pytest.raises(HTTPException) as missing:
            start_pipeline("not-a-job",PipelineRequest(guest_id=ids["guest"]),request,db)
        assert missing.value.status_code==404
        with pytest.raises(HTTPException) as wrong_owner:
            start_pipeline(ids["job"],PipelineRequest(guest_id=ids["other_guest"]),request,db)
        assert wrong_owner.value.status_code==404
    engine.dispose()

def test_pipeline_retry_endpoint_resets_only_failed_run(tmp_path):
    engine,factory,ids,_=database(tmp_path,completed_inputs=True)
    queue=QueueRecorder(); app=SimpleNamespace(state=SimpleNamespace(executor=queue,session_factory=factory,settings=Settings(aws_region="ap-south-1")))
    request=Request({"type":"http","method":"POST","path":"/api/jobs/test/pipeline","headers":[],"app":app})
    with factory() as db:
        run=db.get(PipelineRun,ids["run"]); run.status="failed"; run.stage="failed"; run.failed_stage="recipe_generation"; db.commit()
        response=start_pipeline(ids["job"],PipelineRequest(guest_id=ids["guest"],retry=True),request,db)
        assert response["status"]=="queued" and response["failed_stage"] is None
        assert len(queue.calls)==1
        with pytest.raises(HTTPException) as error:
            start_pipeline(ids["job"],PipelineRequest(guest_id=ids["guest"],retry=True),request,db)
        assert error.value.status_code==409
    engine.dispose()

def test_recipe_listing_retrieval_delete_and_guest_isolation(tmp_path):
    engine,factory,ids,path=database(tmp_path)
    with factory() as db:
        recipe=Recipe(guest_id=ids["guest_pk"],title="Gajar ka halwa",ingredients=[{"name":"carrot","quantity_text":"Ask the cook","quantity_known":False}],steps=[RecipeStep(position=1,instruction="Cook until glossy.",timestamp_seconds=4.25,spoken_phrase="thoda sa",visual_cue="glossy carrots",confidence=.8,uncertainty="Amount unknown",evidence=[Evidence(evidence_type="spoken",content="thoda sa",timestamp_seconds=3.5,source_reference="speech:1",confidence=.9)])])
        db.add(recipe); db.commit(); recipe_id=recipe.id
        guest_token=UUID(ids["guest"]); other_token=UUID(ids["other_guest"])
        listed=list_recipes(guest_token,limit=25,offset=0,db=db)
        assert len(listed)==1 and listed[0].title=="Gajar ka halwa"
        detail=get_recipe(recipe_id,guest_token,db)
        assert detail.steps[0].timestamp_seconds==4.25
        assert detail.steps[0].evidence[0].source_reference=="speech:1"
        assert detail.ingredients[0]["quantity_text"]=="Ask the cook"
        assert RecipeRead.model_validate(detail).ingredients[0].quantity_text=="Ask the cook"
        assert list_recipes(other_token,limit=25,offset=0,db=db)==[]
        with pytest.raises(HTTPException) as error: get_recipe(recipe_id,other_token,db)
        assert error.value.status_code==404
        with pytest.raises(HTTPException): get_recipe("missing",guest_token,db)
    engine.dispose()
    reopened=create_engine(f"sqlite:///{path}")
    with sessionmaker(bind=reopened)() as db:
        assert db.query(Recipe).count()==1
        guest_token=UUID(ids["guest"])
        assert get_recipe(recipe_id,guest_token,db).title=="Gajar ka halwa"
        delete_recipe(recipe_id,guest_token,db)
        assert list_recipes(guest_token,limit=25,offset=0,db=db)==[]
    reopened.dispose()

def test_guest_creation_and_lookup_and_error_redaction(tmp_path):
    from app.services.errors import public_error
    engine,factory,ids,_=database(tmp_path)
    with factory() as db:
        guest=create_guest(GuestCreate(display_name="  Family  "),db)
        assert guest.display_name=="Family" and get_guest(UUID(guest.public_id),db).public_id==guest.public_id
    assert public_error("failed C:\\private\\video.mp4 AWS_SECRET_ACCESS_KEY=abc") == "failed [local path] [redacted credential]"
    engine.dispose()

def test_job_creation_is_idempotent_guest_checked_and_hides_filesystem_paths(tmp_path):
    engine,factory,ids,_=database(tmp_path)
    queue=QueueRecorder(); app=SimpleNamespace(state=SimpleNamespace(executor=queue,session_factory=factory,settings=Settings()))
    request=Request({"type":"http","method":"POST","path":"/api/jobs","headers":[],"app":app})
    with factory() as db:
        job=db.get(Job,ids["job"])
        response=_job_response(job)
        assert "audio_path" not in response["result"]
        assert "path" not in response["result"]["frames"][0]
        same=create_job(JobCreate(upload_id=ids["upload"],guest_id=UUID(ids["guest"])),request,db)
        assert same["id"]==ids["job"] and not queue.calls
        with pytest.raises(HTTPException) as error:
            create_job(JobCreate(upload_id=ids["upload"],guest_id=UUID(ids["other_guest"])),request,db)
        assert error.value.status_code==404
    engine.dispose()

def test_phase6_routes_return_safe_consistent_json_and_schedule_pipeline(tmp_path):
    app=create_app(Settings(database_url=f"sqlite:///{tmp_path/'http.sqlite'}"))
    async def scenario():
        async with app.router.lifespan_context(app):
            queue=QueueRecorder(); app.state.executor=queue
            with app.state.session_factory() as db:
                guest=Guest(display_name="Home cook"); foreign_guest=Guest(display_name="Other cook"); db.add_all([guest,foreign_guest]); db.flush()
                upload=Upload(guest_id=guest.id,filename="halwa.mp4",content_type="video/mp4",size_bytes=8,storage_path=str(tmp_path/"private-video.mp4")); db.add(upload); db.flush()
                job=Job(upload_id=upload.id,status="completed",result={"audio_path":str(tmp_path/"private-audio.wav"),"frames":[{"timestamp_seconds":2.25,"path":str(tmp_path/"private-frame.jpg")}]}); db.add(job); db.flush()
                db.add(Transcript(job_id=job.id,status="completed",segments=[{"text":"thoda sa","start_seconds":2.0}]))
                db.add(VisualAnalysis(job_id=job.id,status="completed",model_id="mock",observations=[{"timestamp_seconds":2.25,"frame_path":str(tmp_path/"private-frame.jpg"),"observation":{"action":"stirring","visible_ingredients":["carrot"],"visual_state":"glossy","visual_evidence":["glossy carrot"],"confidence":.8}}]))
                recipe=Recipe(guest_id=guest.id,job_id=job.id,title="Gajar ka halwa",ingredients=[{"name":"carrot","quantity_text":"Ask the cook","quantity_known":False}],steps=[RecipeStep(position=1,instruction="Stir until glossy.",timestamp_seconds=2.25,evidence=[Evidence(evidence_type="visual",content="glossy carrot",timestamp_seconds=2.25,source_reference="visual:0")])]); db.add(recipe); db.commit()
                guest_id,foreign_guest_id,job_id,recipe_id=guest.public_id,foreign_guest.public_id,job.id,recipe.id
            async with AsyncClient(transport=ASGITransport(app=app),base_url="http://test") as client:
                guest_response=await client.get(f"/api/guests/{guest_id}")
                recipes_response=await client.get("/api/recipes",params={"guest_id":guest_id})
                recipe_response=await client.get(f"/api/recipes/{recipe_id}",params={"guest_id":guest_id})
                job_response=await client.get(f"/api/jobs/{job_id}",params={"guest_id":guest_id})
                pipeline_response=await client.post(f"/api/jobs/{job_id}/pipeline",json={"guest_id":guest_id})
                duplicate=await client.post(f"/api/jobs/{job_id}/pipeline",json={"guest_id":guest_id})
                wrong_owner=await client.get("/api/recipes",params={"guest_id":foreign_guest_id})
            assert guest_response.status_code==200 and guest_response.json()["id"]==guest_id
            assert recipes_response.status_code==200 and len(recipes_response.json())==1
            assert recipe_response.status_code==200 and recipe_response.json()["steps"][0]["evidence"][0]["source_reference"]=="visual:0"
            assert job_response.status_code==200
            serialized=job_response.text+recipes_response.text+recipe_response.text
            assert "private-video" not in serialized and "private-audio" not in serialized and "private-frame" not in serialized
            assert pipeline_response.status_code==202 and pipeline_response.json()["status"]=="queued"
            assert duplicate.json()["id"]==pipeline_response.json()["id"] and len(queue.calls)==1
            assert wrong_owner.status_code==200 and wrong_owner.json()==[]
            assert len(queue.calls[0])==5
    asyncio.run(scenario())

def test_startup_backfills_opaque_ids_for_existing_guest_rows(tmp_path):
    database_url=f"sqlite:///{tmp_path/'legacy.sqlite'}"
    legacy=create_engine(database_url)
    with legacy.begin() as connection:
        connection.execute(text("CREATE TABLE guests (id INTEGER PRIMARY KEY, display_name VARCHAR(120), created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"))
        connection.execute(text("INSERT INTO guests (id, display_name) VALUES (73, 'Existing cook')"))
    legacy.dispose()
    app=create_app(Settings(database_url=database_url))
    async def scenario():
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                guest=db.get(Guest,73)
                assert guest.display_name=="Existing cook"
                assert UUID(guest.public_id).version==4
    asyncio.run(scenario())

def test_startup_recovers_persisted_in_progress_stages(tmp_path):
    engine,factory,ids,path=database(tmp_path)
    with factory() as db:
        job=db.get(Job,ids["job"]); job.status="extracting_audio"
        db.get(Upload,ids["upload"]).status="processing"
        db.add(Transcript(job_id=job.id,status="in_progress"))
        db.add(VisualAnalysis(job_id=job.id,status="processing",model_id="mock"))
        db.add(RecipeGeneration(job_id=job.id,status="processing",model_id="mock"))
        run=db.get(PipelineRun,ids["run"]); run.status="processing"; run.stage="transcription"
        db.commit()
    engine.dispose()
    app=create_app(Settings(database_url=f"sqlite:///{path}"))
    async def scenario():
        async with app.router.lifespan_context(app):
            with app.state.session_factory() as db:
                assert db.get(Job,ids["job"]).status=="failed"
                assert db.get(Upload,ids["upload"]).status.value=="failed"
                assert db.get(PipelineRun,ids["run"]).status=="failed"
                assert db.query(Transcript).filter_by(job_id=ids["job"]).one().status=="failed"
                assert db.query(VisualAnalysis).filter_by(job_id=ids["job"]).one().status=="failed"
                assert db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one().status=="failed"
    asyncio.run(scenario())


def test_pipeline_initial_and_retry_propagate_context_to_recipe(tmp_path, monkeypatch):
    from app.schemas.recipe_generation import RecipeDraft
    from app.workers import recipe_generation as recipe_worker

    engine, factory, ids, _ = database(tmp_path, completed_inputs=True)
    app = SimpleNamespace(
        state=SimpleNamespace(
            executor=QueueRecorder(),
            session_factory=factory,
            settings=Settings(local_demo_mode=True, transcription_provider="demo", visual_analysis_provider="demo"),
        )
    )
    request = Request({"type": "http", "method": "POST", "path": "/api/jobs/test/pipeline", "headers": [], "app": app})
    draft_output = RecipeDraft.model_validate({
        "title": "Fallback Title",
        "description": "Grounded draft.",
        "ingredients": [{"name": "carrot", "quantity_text": None, "evidence_refs": ["visual:0"]}],
        "steps": [{"instruction": "Stir the carrots.", "evidence_refs": ["speech:0", "visual:0"]}],
    })

    # 1. Initial pipeline run propagates context into RecipeGeneration and Recipe.
    monkeypatch.setattr(recipe_worker, "generate_recipe_draft", lambda *args: draft_output)
    with factory() as db:
        db.delete(db.get(PipelineRun, ids["run"]))
        db.commit()
        created = start_pipeline(
            ids["job"],
            PipelineRequest(guest_id=ids["guest"], dish_name="Initial Halwa", cook_name="Nani", language="Hindi"),
            request,
            db,
        )
        run_id = created["id"]

    from app.services.durable_work import execute_one
    assert execute_one(factory, app.state.settings, ids["job"], "pipeline")
    with factory() as db:
        gen = db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one()
        recipe = db.query(Recipe).filter_by(job_id=ids["job"]).one()
        assert gen.context == {"dish_name": "Initial Halwa", "cook_name": "Nani", "language": "Hindi"}
        assert recipe.title == "Initial Halwa"
        assert recipe.cook_name == "Nani"
        assert recipe.language == "Hindi"

    # 2. Failed RecipeGeneration retried via pipeline with updated context updates RecipeGeneration.context and Recipe.
    with factory() as db:
        db.delete(db.query(Recipe).filter_by(job_id=ids["job"]).one())
        gen = db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one()
        gen.status = "failed"
        gen.error_details = "temporary failure"
        run = db.get(PipelineRun, run_id)
        run.status = "failed"
        run.stage = "failed"
        run.failed_stage = "recipe_generation"
        from app.models import WorkItem
        item = db.query(WorkItem).filter_by(job_id=ids["job"], kind="pipeline").one()
        item.status = "failed"
        db.commit()

        retried = start_pipeline(
            ids["job"],
            PipelineRequest(
                guest_id=ids["guest"],
                retry=True,
                dish_name="Updated Payasam",
                cook_name="Amma",
                language="Telugu",
            ),
            request,
            db,
        )
        assert retried["status"] == "queued"

    from app.services.durable_work import execute_one
    assert execute_one(factory, app.state.settings, ids["job"], "pipeline")
    with factory() as db:
        gen = db.query(RecipeGeneration).filter_by(job_id=ids["job"]).one()
        recipe = db.query(Recipe).filter_by(job_id=ids["job"]).one()
        assert gen.status == "completed"
        assert gen.context == {"dish_name": "Updated Payasam", "cook_name": "Amma", "language": "Telugu"}
        assert recipe.title == "Updated Payasam"
        assert recipe.cook_name == "Amma"
        assert recipe.language == "Telugu"
    engine.dispose()
