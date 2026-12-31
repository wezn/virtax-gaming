// Optional, bounded second CUDA context for vm_contention_test. Keep the
// completed work count so a latency win can't hide starving the other job.
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cuda_runtime.h>
#include <sys/prctl.h>
#include <unistd.h>

using Clock = std::chrono::steady_clock;
static volatile sig_atomic_t stop;
static void finish(int) { stop = 1; }

static void check(cudaError_t error) {
    if (error != cudaSuccess) {
        fprintf(stderr, "%s\n", cudaGetErrorString(error));
        exit(1);
    }
}

__global__ void fill(float *result, int iterations) {
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    const float x = (float)i * .000007f;
    float a = x, b = x + .2f, c = x + .4f, d = x + .6f;
    for (int k = 0; k < iterations; k++) {
#pragma unroll
        for (int t = 0; t < 12; t++) {
            a = fmaf(a, .999993f, .00003f);
            b = fmaf(b, .999997f, .00002f);
            c = fmaf(c, .999989f, .00004f);
            d = fmaf(d, .999991f, .00007f);
        }
    }
    result[i] = a + b + c + d;
}

int main(int argc, char **argv) {
    if (argc != 3)
        return 2;
    const long iterations = strtol(argv[1], nullptr, 10), batch = strtol(argv[2], nullptr, 10);
    if (iterations < 1 || iterations > 60000 || batch < 1 || batch > 24)
        return 2;
    const auto owner = getppid();
    signal(SIGTERM, finish);
    signal(SIGINT, finish);
    if (owner <= 1 || prctl(PR_SET_PDEATHSIG, SIGTERM) || owner != getppid())
        return 3;
    int sm;
    check(cudaSetDeviceFlags(cudaDeviceScheduleBlockingSync));
    check(cudaDeviceGetAttribute(&sm, cudaDevAttrMultiProcessorCount, 0));
    const int blocks = sm * 8;
    float *buffer = nullptr;
    check(cudaMalloc(&buffer, blocks * 256 * sizeof(float)));
    fill<<<blocks, 256>>>(buffer, 128);
    check(cudaDeviceSynchronize());
    puts("ready");
    fflush(stdout);
    const auto start = Clock::now();
    long completed = 0;
    while (!stop && Clock::now() - start < std::chrono::seconds(90)) {
        for (int n = 0; n < batch; n++)
            fill<<<blocks, 256>>>(buffer, iterations);
        check(cudaDeviceSynchronize());
        completed += batch;
    }
    const double seconds = std::chrono::duration<double>(Clock::now() - start).count();
    check(cudaFree(buffer));
    if (!completed || !stop)
        return 4;
    printf("%ld %.6f\n", completed, seconds);
}
