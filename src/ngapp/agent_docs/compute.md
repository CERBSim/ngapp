# Compute functions

Work that is too heavy for the browser runs as a job in a compute
environment of the platform. The constructor of the app runs in the job too
(compute functions are found by component path), so it must stay cheap; see
the rule in `AGENTS.md`.

## Compute resources

A `ComputeEnvironment` in `AppConfig.compute_environments` declares the most a
job may use; a `@compute` call may only reduce it. Memory values are MB,
strings like `"512M"` or `"8G"` work everywhere.

```python
ComputeEnvironment(name="default", cpus=8, memory="32G", gpu_memory="80G", scratch="50G")

@compute                                  # gets cpus=8, memory=32G, no gpu
@compute(cpus=1, memory="1G")             # reduced, for cheap functions
@compute(gpu_memory="20G", scratch="10G") # gpu and scratch only when asked
```

- `cpus`, `memory`: what a call gets when it asks for nothing; requests above
  them are rejected. Size the environment for its largest job and reduce in
  cheap calls, or give heavy functions their own environment (environments
  with the same dependencies share the image).
- `gpu_memory`, `scratch`: only reserved per call, at most the environment's
  value; 0 (the default) means not available. A job runs on one gpu and jobs
  share a gpu: request what the function actually allocates (a reservation,
  not an enforced quota); the full device memory gives the gpu exclusively.
- Queue order is not a knob: jobs of the app's administrators go first.

