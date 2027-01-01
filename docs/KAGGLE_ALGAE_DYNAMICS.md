# Running Algae Dynamics on Kaggle with ModelsHub

This is the intended no-reupload workflow for the Algae Dynamics project. It
does not upload the full dataset to ModelsHub or create another Kaggle dataset.

## Current compatibility status

The existing `algae_dynamics.train` command supports both its local options
and the ModelsHub runner contract:

- `--config` reads YAML sections for model, training, and optional MLflow
  tracking; explicit CLI options override training values.
- The command resolves Kaggle's mounted `modulated_dataset/` subdirectory and writes
  metrics, weights, and resume metadata to `--output-dir`.
- Cloud kernels install the project's `requirements-cloud.txt` in addition
  to the ModelsHub runner package.
- With `tracking.mlflow.enabled: true`, the command uses ModelsHub-injected
  `MLFLOW_TRACKING_URI`, username, and password, logs epoch/final metrics and
  artifacts, and can register the Keras model in the MLflow Model Registry.
- ModelsHub can pass one explicitly attached Kaggle dataset mount directly as
  `--data-dir`. Multiple mounts without a Hub dataset spec are rejected as
  ambiguous.

The Algae Dynamics and ModelsHub integration branches are published, but the
runner changes are not active on the live Hub. Before submitting a run:

1. Deploy the ModelsHub integration branch so the service can attach and pass
   the Kaggle dataset mount to the runner.
2. Ensure the Hub's configured repository is Algae Dynamics. The Hub currently
   has one global `REPO_URL`, and `--branch` only selects a branch within that
   repository. On a shared Hub still serving WOModels, use a separate
   Algae-configured deployment or add allowlisted per-job repository selection;
   do not change the shared repository setting blindly.

A local one-epoch smoke has verified MLflow metric/artifact logging and
registered `algae-dynamics-tcn-smoke`. It does not verify execution on
ModelsHub or Kaggle.

Do not submit until both updated branches are available to the Hub and Kaggle.

## Dataset: use the existing Kaggle copy

The supplied Kaggle page is publicly accessible as
[`mariodandrea/simulated-chlamydomonas`](https://www.kaggle.com/mariodandrea/simulated-chlamydomonas).
It reports 5,003 files and about 52.24 GB unpacked. Attach that existing
dataset as a Kaggle Notebook input; do not upload the full local dataset to
ModelsHub, Kaggle again, or Google Drive.

Use `mariodandrea/simulated-chlamydomonas` for `--kaggle-dataset`. Kaggle
mounts the dataset with a top-level `modulated_dataset/` folder, which the
Algae Dynamics Hub entrypoint resolves. With exactly one attached dataset,
the runner passes its mounted path directly as `--data-dir`; it does not copy
the dataset.

Kaggle is the practical choice for this dataset because it can mount its
existing copy directly. Colab would require authenticating to Kaggle and
downloading the dataset into the Colab runtime, or transferring it elsewhere;
neither avoids moving the large dataset. Use Colab only for a deliberately
small subset that has already been prepared.

## Configure ModelsHub

Authenticate to the intended ModelsHub deployment and store the Kaggle
credentials in the per-user vault. The Kaggle account needs permission to
submit kernels; the dataset itself is public.

```console
modelshub auth login --hub-url https://your-modelshub-host.example
modelshub creds set-kaggle
modelshub creds test kaggle
```

If the project repository is private, configure a read-only GitHub token in
the ModelsHub Credentials UI as well. Do not put Kaggle or GitHub tokens in
the notebook, experiment config, source code, or command-line arguments.

## Submit and monitor

After the Algae Dynamics branch has been published and the ModelsHub runner
branch deployed, submit using the main training command, smoke YAML config,
and canonical Kaggle dataset reference:

```console
modelshub submit --backend kaggle --model-family tcn --entrypoint algae_dynamics.train --config configs/kaggle-smoke.yaml --branch kaggle/modelshub-entrypoint --kaggle-dataset mariodandrea/simulated-chlamydomonas --max-runtime-minutes 60
```

With one `--kaggle-dataset` input, the runner uses its mounted path as
`--data-dir` without copying it. Do not add `--dataset` unless the data has
also been registered in ModelsHub's layered-batch registry. That registry is
a separate storage workflow and can involve uploading batches.

The Algae Dynamics branch in this example must be published to the repository
configured in ModelsHub, and the ModelsHub branch must be deployed, before
starting the job. The YAML config limits training to 15 simulations and one
epoch; the Kaggle input itself is still the full dataset.

Use the returned job ID to inspect progress and logs:

```console
modelshub status your-job-id
modelshub logs your-job-id
modelshub kaggle-logs --slug your-kaggle-username/your-kernel-slug
```

The ModelsHub CLI and the Kaggle kernel must both be able to reach the Hub.
Check the job status and kernel logs before retrying a failed submission; do
not repeatedly submit jobs while the compatibility issues remain.

## Small-sample tests

The smoke YAML sets `num_samples: 15` and `epochs: 1`. This limits training
work after the dataset is mounted; it does not make Kaggle mount or download
only those files. For a true small-data transfer, prepare a subset using the
dataset's actual file layout, validate it, and publish only that subset as a
separate Kaggle dataset.
