import asyncio

from cortex_common.artifacts import artifact_identity, delete_artifacts, model_artifacts
from cortex_common.db import advisory_lock, get_db
from cortex_common.models import (
    DriftReport,
    ModelDeployment,
    ModelMetricsHistory,
    ModelVersion,
    ReferenceDistribution,
    RegisteredModel,
    RetrainingJob,
    ScheduledTrigger,
)
from cortex_common.security import guarded
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import repository
from ..metrics import refresh_production_gauge
from ..schemas import RegisteredModelCreate, RegisteredModelResponse

router = APIRouter()

RETAINED = "retained"  # a tag set by callers that need every version kept


@router.post("/", response_model=RegisteredModelResponse, status_code=201)
async def create_model(body: RegisteredModelCreate, db: AsyncSession = Depends(get_db)):
    if await db.scalar(
        select(RegisteredModel.id).where(RegisteredModel.name == body.name)
    ):
        raise HTTPException(409, f"Model '{body.name}' already registered")
    model = RegisteredModel(**body.model_dump())
    db.add(model)
    await db.commit()
    return model


@router.get("/", response_model=list[RegisteredModelResponse])
async def list_models(db: AsyncSession = Depends(get_db)):
    result = await db.scalars(select(RegisteredModel).order_by(RegisteredModel.name))
    return result.all()


@router.get("/{model_name}", response_model=RegisteredModelResponse)
async def get_model(model_name: str, db: AsyncSession = Depends(get_db)):
    return await repository.get_model(db, model_name)


@router.post("/{model_name}/retain", status_code=204)
@guarded
async def retain_model(model_name: str, db: AsyncSession = Depends(get_db)):
    """
    Keep a model and its files: something stored elsewhere names its versions.
    """
    model = await repository.get_model(db, model_name, lock=True)
    model.tags = {**(model.tags or {}), RETAINED: True}
    await db.commit()


@router.delete("/{model_name}/retain", status_code=204)
async def release_model(model_name: str, db: AsyncSession = Depends(get_db)):
    """Allow a retained model to be deleted again."""
    model = await repository.get_model(db, model_name, lock=True)
    model.tags = {k: v for k, v in (model.tags or {}).items() if k != RETAINED}
    await db.commit()


@router.delete("/{model_name}", status_code=204)
async def delete_model(model_name: str, db: AsyncSession = Depends(get_db)):
    """Delete the model and everything that a new one of that name would inherit.

    Prediction logs and past deployments are kept as an audit trail.
    """
    # The same locks as deploying and starting a job, so neither can slip in.
    await advisory_lock(db, f"deploy:{model_name}")
    await advisory_lock(db, f"job:{model_name}")
    model = await repository.get_model(db, model_name, lock=True)
    if (model.tags or {}).get(RETAINED):
        raise HTTPException(
            409,
            f"'{model_name}' is retained: release it first, and only when "
            "nothing needs its versions any more",
        )
    deployed = await db.scalar(
        select(ModelDeployment.id).where(
            ModelDeployment.model_name == model_name, ModelDeployment.is_active
        )
    )
    if deployed:
        raise HTTPException(409, "Undeploy the model before deleting it")
    training = await db.scalar(
        select(RetrainingJob.id).where(
            RetrainingJob.model_name == model_name,
            RetrainingJob.status.in_(("pending", "running")),
        )
    )
    if training:
        raise HTTPException(409, f"Wait for retraining job #{training} to finish")

    # Listed before the commit, so a new model's uploads are never touched.
    stored = await asyncio.to_thread(model_artifacts, model_name)
    for table in (
        ModelMetricsHistory,
        ScheduledTrigger,
        ReferenceDistribution,
        DriftReport,
        RetrainingJob,
    ):
        await db.execute(delete(table).where(table.model_name == model_name))
    await db.delete(model)  # versions are removed by the foreign key cascade
    await db.flush()
    # Another model may have registered one of these files as its own.
    used = await db.scalars(
        select(ModelVersion.artifact_uri).union(
            select(ModelDeployment.artifact_uri).where(ModelDeployment.is_active)
        )
    )
    in_use = {artifact_identity(uri) for uri in used}
    await db.commit()
    await asyncio.to_thread(
        delete_artifacts,
        [uri for uri in stored if artifact_identity(uri) not in in_use],
    )
    await refresh_production_gauge(db)
