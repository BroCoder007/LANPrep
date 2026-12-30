# Training and prediction in LANPrep

LANPrep trains binary logistic classifiers and linear regression models on tabular CSV data using CPU workers. One computer can run the whole job. Additional Windows, macOS and Linux peers running the same release can join a shared job. Keep the host online until output is written.

## Try the included data

1. Import [train.yaml](examples/train.yaml) with [training.csv](examples/training.csv) in the same directory. The 120 rows are synthetic.
2. Validate the recipe, choose local processing or pair trusted workers, and start the job.
3. Inspect the new `trained` folder. Compare validation loss across epochs in `history.csv` and check the held-out metrics in `report.json`.
4. Import [predict.yaml](examples/predict.yaml). The recipe uses `trained/model.json`. Choose a new CSV with the same feature names to score unseen data. Running the provided data again is a workflow check only.

Relative paths use the YAML file's folder. Select a fresh output destination for each job. A training output is a directory. A prediction output is one CSV file.

## Train a binary classifier

```yaml
format: train
input: training.csv
output: trained
features: [hours, quizzes, track]
target: label
model: logistic
learning_rates: [0.03, 0.1, 0.2]
epochs: 40
patience: 6
seed: 42
validation_fraction: 0.15
test_fraction: 0.15
batch_rows: 16
```

For regression on this sample, change `model` to `linear`, `target` to `score` and `output` to a new directory. Keep both `score` and `label` out of the features. Those columns encode related outcomes in this example.

| Setting | Behavior |
| --- | --- |
| `features` | Required list of 1–256 distinct input columns. Exclude targets, identifiers and fields unavailable at prediction time. |
| `target` | One nonblank target value per record. Logistic training needs exactly two classes with at least three examples each. Linear training needs at least three examples with finite numeric targets. |
| `categorical` | Optional list of features to treat as categories, including numeric identifiers such as region codes. Other types are inferred from training data. |
| `seed` | Integer from 0 through 4294967295. Default 42. Controls reproducible split assignment. |
| `validation_fraction`, `test_fraction` | Each defaults to 0.15 and accepts 0.01–0.45. Within each class, or over all rows for regression, each held-out count is rounded down with a minimum of one. |
| `epochs`, `patience` | Defaults 40 and 6. Each accepts 1–1000. Stop when no candidate improves the best validation loss for the specified number of epochs. |
| `learning_rate` | One positive gradient step size from 0.000000001 to 10. Default 0.1. Reduce it if loss grows or training diverges. |
| `learning_rates` | Use in place of `learning_rate` to compare 1–8 distinct step sizes in parallel on identical splits. |
| `l2` | Regularization strength, 0–100. Default 0. The intercept is excluded. |
| `batch_rows` | Maximum rows per worker task, 1–100000. Default 512. Smaller tasks improve load balancing at the cost of more transfers. |
| `lease_seconds` | Time until a delayed task becomes eligible for reassignment, 1–86400. Default 120. |
| `resume` | Optional path to a saved training checkpoint. |

## How a shared job works

The host reads UTF-8 CSV with a header, checks field counts and trims selected values. Splitting comes before fitting the feature transforms. Classification splits are stratified by class. Numeric features use training-set mean imputation and standardization. Other features use one-hot encoding with separate missing and unknown positions. Blank cells count as missing. Constant features use a scale of one. Linear targets are standardized with training statistics and returned to their original units for evaluation and prediction.

The host distributes encoded rows, training or validation labels and candidate coefficients. Workers return summed gradients and losses. The host aggregates in batch order, divides the summed training gradient by the training row count and takes one gradient descent step per epoch. This is synchronous full-batch optimization. `batch_rows` affects transfer size. Adding peers may slow down small datasets.

The first worker round computes initial gradients. Each epoch then evaluates all candidates and computes training gradients for the next step. Only training rows contribute gradients. The lowest validation loss across all candidates and epochs selects the exported coefficients. The last round uses that model to score the reserved test rows once. Keep an independent final test set if you compare multiple recipes based on their results. Random splits do not account for duplicate subjects, time series or grouped records.

## Read the outputs

| File | Contents |
| --- | --- |
| `model.json` | Portable feature schema, learned preprocessing values, class mapping or target scaling, and best coefficients. |
| `report.json` | Split counts, selected epoch and learning rate, validation loss, input fingerprint, training settings and held-out metrics. |
| `history.csv` | Training and validation loss plus the winning learning rate for each epoch. The winning candidate can change between epochs. |
| `predictions.csv` | Held-out record numbers in source order, starting at 1 after the header, with actual values and predictions. |
| `checkpoint.json` | Completed epoch, training history and state for continuing training. |

Logistic loss is binary cross-entropy. The second class in lexicographic order is positive. Its probability uses a 0.5 decision threshold. Test metrics include accuracy, precision, recall, F1 and log loss. Precision and recall use zero when their denominator is zero.

Linear loss is half the mean squared error on standardized targets. Test MAE and RMSE use the original target units. R² is null for a constant test target.

## Continue interrupted training

After each completed epoch the host writes a sibling checkpoint, for example `trained.checkpoint.json`. An interruption before the first completed epoch requires restarting. For later interruptions add `resume: trained.checkpoint.json` to the recipe, preserving the input, feature list, target, split settings, candidate rates and regularization. Set `epochs` to a total greater than the saved epoch. A successful job moves the checkpoint into the output folder. To continue a completed job, set `resume: trained/checkpoint.json` and choose a new output folder.

## Score new records

```yaml
format: predict
model: trained/model.json
input: training.csv
output: predictions.csv
```

The target is optional for prediction. Extra columns are retained. The output appends `prediction` plus `probability` for classifiers. Rename any existing columns with these names. Transformations reuse the saved training statistics. Unseen categories occupy the unknown position.

## Practical limits

- Training and prediction fit the rows and encoded matrix in host memory. Limits are 500,000 records, 10 million raw cells, 10 million encoded cells and 2,048 encoded columns including the intercept. Available RAM can impose smaller limits.
- Use trusted peers and files. Workers and relays receive sensitive values. Saved artifacts can reveal training categories and summary statistics. Keep outputs private when appropriate.
- This workflow supports the two listed supervised models. It does not run arbitrary code, GPU training, deep neural networks or production inference services.
