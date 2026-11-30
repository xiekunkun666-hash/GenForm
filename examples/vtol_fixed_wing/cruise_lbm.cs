using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.CompilerServices;
using System.Threading.Tasks;

internal sealed unsafe class CruiseLbm
{
    private const int Q = 19;
    private const float Third = 1f / 3f;
    private static readonly int[] Cx = {0,1,-1,0,0,0,0,1,-1,1,-1,1,-1,1,-1,0,0,0,0};
    private static readonly int[] Cy = {0,0,0,1,-1,0,0,1,-1,-1,1,0,0,0,0,1,-1,1,-1};
    private static readonly int[] Cz = {0,0,0,0,0,1,-1,0,0,0,0,1,-1,-1,1,1,-1,-1,1};
    private static readonly float[] Weight = {
        Third,1f/18,1f/18,1f/18,1f/18,1f/18,1f/18,1f/36,1f/36,1f/36,1f/36,
        1f/36,1f/36,1f/36,1f/36,1f/36,1f/36,1f/36,1f/36
    };

    private readonly int nx, ny, nz, yz, cells;
    private readonly bool channel;
    private readonly float tau0, smagFactor, uxIn, uzIn, acceleration;
    private readonly double cgx, cgy, cgz;
    private readonly ParallelOptions parallel;
    private readonly int[] offsets = new int[Q];
    private readonly uint[] walls, edges;
    private readonly double[] rowLoads;
    private readonly int[] invalid;
    private float[] current, next;

    private CruiseLbm(int nx, int ny, int nz, int threads, byte[] solid, bool channel,
                      float tau0, float smag, float uxIn, float uzIn, float acceleration,
                      double cgx, double cgy, double cgz)
    {
        this.nx = nx; this.ny = ny; this.nz = nz; yz = ny * nz; cells = checked(nx * yz);
        this.channel = channel; this.tau0 = tau0; smagFactor = 18f * smag * smag;
        this.uxIn = uxIn; this.uzIn = uzIn; this.acceleration = acceleration;
        this.cgx = cgx; this.cgy = cgy; this.cgz = cgz;
        parallel = new ParallelOptions { MaxDegreeOfParallelism = threads };
        walls = new uint[cells]; edges = new uint[cells]; rowLoads = new double[nx * 6]; invalid = new int[nx];
        current = new float[checked(cells * Q)]; next = new float[checked(cells * Q)];
        for (int direction = 0; direction < Q; ++direction)
            offsets[direction] = (Cx[direction] * yz + Cy[direction] * nz + Cz[direction]) * Q;
        Parallel.For(0, nx, parallel, xpos => {
            for (int ypos = 0; ypos < ny; ++ypos)
            for (int zpos = 0; zpos < nz; ++zpos)
            {
                int cell = xpos * yz + ypos * nz + zpos;
                if (solid[cell] != 0) { walls[cell] = 1; continue; }
                uint wall = 0, edge = 0;
                for (int direction = 1; direction < Q; ++direction)
                {
                    int destX = xpos + Cx[direction], destY = ypos + Cy[direction], destZ = zpos + Cz[direction];
                    bool outside = destX < 0 || destX >= nx || destY < 0 || destY >= ny || destZ < 0 || destZ >= nz;
                    if (outside)
                    {
                        edge |= 1u << direction;
                        if (!channel) continue;
                        destX = Wrap(destX, nx); destY = Wrap(destY, ny);
                    }
                    if (solid[destX * yz + destY * nz + destZ] != 0) wall |= 1u << direction;
                }
                walls[cell] = wall; edges[cell] = edge;
                for (int direction = 0; direction < Q; ++direction)
                    current[cell * Q + direction] = Equilibrium(direction, 1f, uxIn, 0, uzIn);
            }
        });
    }

    private static int Wrap(int index, int count) { return index < 0 ? index + count : (index >= count ? index - count : index); }
    private static int Opposite(int direction) { return direction + ((direction & 1) == 1 ? 1 : -1); }

    private static float Equilibrium(int direction, float rho, float ux, float uy, float uz)
    {
        float projection = Cx[direction] * ux + Cy[direction] * uy + Cz[direction] * uz;
        return Weight[direction] * ((rho - 1f) + rho * (3f * projection + 4.5f * projection * projection
                                      - 1.5f * (ux * ux + uy * uy + uz * uz)));
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    private static void Pair(float* positive, float* negative, float dot, float stress,
                             float baseTerm, float rho, float weight)
    {
        float even = weight * (baseTerm + 4.5f * rho * dot * dot + stress);
        float odd = (3f * weight) * rho * dot;
        *positive = even + odd;
        *negative = even - odd;
    }

    private void Step()
    {
        Parallel.For(0, nx, parallel, CollidePlane);
        for (int xpos = 0; xpos < nx; ++xpos)
            if (invalid[xpos] >= 0)
                throw new ArithmeticException("LBM stability guard: nonfinite population moments, rho outside (0.65,1.35), " +
                                              "or lattice speed >= 0.35 at flat cell " + invalid[xpos]);
        if (!channel) ApplyExterior();
        float[] swap = current; current = next; next = swap;
    }

    private void CollidePlane(int xpos)
    {
        float* buffer = stackalloc float[Q];
        int bad = -1;
        double forceX = 0, forceY = 0, forceZ = 0, momentX = 0, momentY = 0, momentZ = 0;
        fixed (float* input = current, output = next)
        {
            int cell = xpos * yz;
            for (int ypos = 0; ypos < ny; ++ypos)
            for (int zpos = 0; zpos < nz; ++zpos, ++cell)
            {
                uint wall = walls[cell], edge = edges[cell];
                if (wall == 1) continue;
                int index = cell * Q;
                float* pop = input + index;
                float aa = pop[1] + pop[2], bb = pop[3] + pop[4], cc = pop[5] + pop[6];
                float dd = pop[7] + pop[8], ee = pop[9] + pop[10], ff = pop[11] + pop[12];
                float gg = pop[13] + pop[14], hh = pop[15] + pop[16], ii = pop[17] + pop[18];
                float ax = pop[1] - pop[2], by = pop[3] - pop[4], cz = pop[5] - pop[6];
                float xy = pop[7] - pop[8], xmY = pop[9] - pop[10], xz = pop[11] - pop[12];
                float xmZ = pop[13] - pop[14], yzPos = pop[15] - pop[16], ymZ = pop[17] - pop[18];
                float drho = pop[0] + aa + bb + cc + dd + ee + ff + gg + hh + ii;
                float rho = 1f + drho;
                float invRho = 1f / rho;
                float ux = (ax + xy + xmY + xz + xmZ) * invRho;
                float uy = (by + xy - xmY + yzPos + ymZ) * invRho;
                float uz = (cz + xz - xmZ + yzPos - ymZ) * invRho;
                float speed2 = ux * ux + uy * uy + uz * uz;
                if (!(rho > 0.65f && rho < 1.35f && speed2 < 0.1225f)) { bad = cell; break; }
                float latticePressure = drho * Third;
                float pxx = aa + dd + ee + ff + gg - latticePressure - rho * ux * ux;
                float pyy = bb + dd + ee + hh + ii - latticePressure - rho * uy * uy;
                float pzz = cc + ff + gg + hh + ii - latticePressure - rho * uz * uz;
                float pxy = dd - ee - rho * ux * uy;
                float pxz = ff - gg - rho * ux * uz;
                float pyz = hh - ii - rho * uy * uz;
                float tau = tau0;
                if (smagFactor > 0f)
                {
                    float norm = (float)Math.Sqrt(2f * (pxx * pxx + pyy * pyy + pzz * pzz) +
                                                   4f * (pxy * pxy + pxz * pxz + pyz * pyz));
                    tau = 0.5f * (tau0 + (float)Math.Sqrt(tau0 * tau0 + smagFactor * norm * invRho));
                }
                float scale = 4.5f * (1f - 1f / tau);
                pxx *= scale; pyy *= scale; pzz *= scale;
                pxy *= 2f * scale; pxz *= 2f * scale; pyz *= 2f * scale;
                float negTrace = -(pxx + pyy + pzz) * Third;
                if (channel)
                {
                    ux += acceleration;
                    speed2 = ux * ux + uy * uy + uz * uz;
                }
                float baseTerm = drho - 1.5f * rho * speed2;
                float* dest = output + index;
                dest[0] = Third * (baseTerm + negTrace);
                if ((wall | edge) == 0)
                {
                    int off;
                    off = offsets[1]; Pair(dest + off + 1, dest - off + 2, ux, pxx + negTrace, baseTerm, rho, 1f / 18);
                    off = offsets[3]; Pair(dest + off + 3, dest - off + 4, uy, pyy + negTrace, baseTerm, rho, 1f / 18);
                    off = offsets[5]; Pair(dest + off + 5, dest - off + 6, uz, pzz + negTrace, baseTerm, rho, 1f / 18);
                    off = offsets[7]; Pair(dest + off + 7, dest - off + 8, ux + uy, pxx + pyy + pxy + negTrace, baseTerm, rho, 1f / 36);
                    off = offsets[9]; Pair(dest + off + 9, dest - off + 10, ux - uy, pxx + pyy - pxy + negTrace, baseTerm, rho, 1f / 36);
                    off = offsets[11]; Pair(dest + off + 11, dest - off + 12, ux + uz, pxx + pzz + pxz + negTrace, baseTerm, rho, 1f / 36);
                    off = offsets[13]; Pair(dest + off + 13, dest - off + 14, ux - uz, pxx + pzz - pxz + negTrace, baseTerm, rho, 1f / 36);
                    off = offsets[15]; Pair(dest + off + 15, dest - off + 16, uy + uz, pyy + pzz + pyz + negTrace, baseTerm, rho, 1f / 36);
                    off = offsets[17]; Pair(dest + off + 17, dest - off + 18, uy - uz, pyy + pzz - pyz + negTrace, baseTerm, rho, 1f / 36);
                    continue;
                }
                Pair(buffer + 1, buffer + 2, ux, pxx + negTrace, baseTerm, rho, 1f / 18);
                Pair(buffer + 3, buffer + 4, uy, pyy + negTrace, baseTerm, rho, 1f / 18);
                Pair(buffer + 5, buffer + 6, uz, pzz + negTrace, baseTerm, rho, 1f / 18);
                Pair(buffer + 7, buffer + 8, ux + uy, pxx + pyy + pxy + negTrace, baseTerm, rho, 1f / 36);
                Pair(buffer + 9, buffer + 10, ux - uy, pxx + pyy - pxy + negTrace, baseTerm, rho, 1f / 36);
                Pair(buffer + 11, buffer + 12, ux + uz, pxx + pzz + pxz + negTrace, baseTerm, rho, 1f / 36);
                Pair(buffer + 13, buffer + 14, ux - uz, pxx + pzz - pxz + negTrace, baseTerm, rho, 1f / 36);
                Pair(buffer + 15, buffer + 16, uy + uz, pyy + pzz + pyz + negTrace, baseTerm, rho, 1f / 36);
                Pair(buffer + 17, buffer + 18, uy - uz, pyy + pzz - pyz + negTrace, baseTerm, rho, 1f / 36);
                for (int direction = 1; direction < Q; ++direction)
                {
                    uint bit = 1u << direction;
                    if ((wall & bit) != 0)
                    {
                        dest[Opposite(direction)] = buffer[direction];
                        double impulse = 2.0 * ((double)buffer[direction] + Weight[direction]);
                        double fx = impulse * Cx[direction], fy = impulse * Cy[direction], fz = impulse * Cz[direction];
                        double rx = xpos + 0.5 - cgx, ry = ypos + 0.5 - cgy, rz = zpos + 0.5 - cgz;
                        forceX += fx; forceY += fy; forceZ += fz;
                        momentX += ry * fz - rz * fy; momentY += rz * fx - rx * fz; momentZ += rx * fy - ry * fx;
                    }
                    else if ((edge & bit) == 0) dest[offsets[direction] + direction] = buffer[direction];
                    else if (channel)
                    {
                        int other = Wrap(xpos + Cx[direction], nx) * yz + Wrap(ypos + Cy[direction], ny) * nz + zpos + Cz[direction];
                        output[other * Q + direction] = buffer[direction];
                    }
                }
            }
        }
        invalid[xpos] = bad;
        int row = xpos * 6;
        rowLoads[row] = forceX; rowLoads[row + 1] = forceY; rowLoads[row + 2] = forceZ;
        rowLoads[row + 3] = momentX; rowLoads[row + 4] = momentY; rowLoads[row + 5] = momentZ;
    }

    private void ApplyExterior()
    {
        float* equilibrium = stackalloc float[Q];
        for (int direction = 0; direction < Q; ++direction)
            equilibrium[direction] = Equilibrium(direction, 1, uxIn, 0, uzIn);
        fixed (float* output = next)
        {
            for (int planeOffset = 0; planeOffset < yz; ++planeOffset)
            {
                SetExterior(output + planeOffset * Q, equilibrium);
                SetExterior(output + ((nx - 1) * yz + planeOffset) * Q, output + ((nx - 2) * yz + planeOffset) * Q);
            }
            for (int xpos = 1; xpos < nx; ++xpos)
            {
                float* plane = output + xpos * yz * Q;
                for (int zpos = 0; zpos < nz; ++zpos)
                {
                    SetExterior(plane + zpos * Q, equilibrium);
                    SetExterior(plane + ((ny - 1) * nz + zpos) * Q, equilibrium);
                }
                for (int ypos = 1; ypos < ny - 1; ++ypos)
                {
                    SetExterior(plane + ypos * nz * Q, equilibrium);
                    SetExterior(plane + (ypos * nz + nz - 1) * Q, equilibrium);
                }
            }
        }
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    private static void SetExterior(float* dest, float* values)
    {
        for (int direction = 0; direction < Q; ++direction) dest[direction] = values[direction];
    }

    private void Macros(int cell, out double rho, out double ux, out double uy, out double uz)
    {
        int index = cell * Q;
        rho = 1; ux = 0; uy = 0; uz = 0;
        for (int direction = 0; direction < Q; ++direction)
        {
            double value = current[index + direction];
            rho += value; ux += value * Cx[direction]; uy += value * Cy[direction]; uz += value * Cz[direction];
        }
        ux = ux / rho + 0.5 * acceleration; uy /= rho; uz /= rho;
    }

    private void Diagnostics(double[] stats)
    {
        stats[0] = double.PositiveInfinity; stats[1] = double.NegativeInfinity; stats[2] = 0;
        double min = stats[0], max = stats[1], maxSpeed2 = 0;
        object gate = new object();
        Parallel.For(0, nx, parallel, xpos => {
            double low = double.PositiveInfinity, high = double.NegativeInfinity, speed2 = 0;
            for (int cell = xpos * yz; cell < (xpos + 1) * yz; ++cell)
            {
                if (walls[cell] == 1) continue;
                double rho, ux, uy, uz;
                Macros(cell, out rho, out ux, out uy, out uz);
                low = Math.Min(low, rho); high = Math.Max(high, rho);
                speed2 = Math.Max(speed2, ux * ux + uy * uy + uz * uz);
            }
            lock (gate) { min = Math.Min(min, low); max = Math.Max(max, high); maxSpeed2 = Math.Max(maxSpeed2, speed2); }
        });
        stats[0] = min; stats[1] = max; stats[2] = Math.Sqrt(3 * maxSpeed2);
    }

    private void AddSample(double[] slice, int offset, int cell)
    {
        if (walls[cell] == 1) return;
        double rho, ux, uy, uz;
        Macros(cell, out rho, out ux, out uy, out uz);
        slice[offset] += ux; slice[offset + 1] += uy; slice[offset + 2] += uz;
        slice[offset + 3] += ux * ux + uy * uy + uz * uz;
    }

    private void Slices(double[] slice, int cutX, int cutY, int cutZ)
    {
        int offset = 0;
        for (int xpos = 0; xpos < nx; ++xpos)
        for (int zpos = 0; zpos < nz; ++zpos, offset += 4)
            AddSample(slice, offset, xpos * yz + cutY * nz + zpos);
        for (int xpos = 0; xpos < nx; ++xpos)
        for (int ypos = 0; ypos < ny; ++ypos, offset += 4)
            AddSample(slice, offset, xpos * yz + ypos * nz + cutZ);
        for (int ypos = 0; ypos < ny; ++ypos)
        for (int zpos = 0; zpos < nz; ++zpos, offset += 4)
            AddSample(slice, offset, cutX * yz + ypos * nz + zpos);
    }

    private static void Run(string inputPath, string outputPath)
    {
        Directory.CreateDirectory(outputPath);
        using (BinaryReader input = new BinaryReader(File.OpenRead(inputPath)))
        {
            if (input.ReadUInt32() != 0x314D424C) throw new InvalidDataException("Incorrect LBM input format");
            int nx = input.ReadInt32(), ny = input.ReadInt32(), nz = input.ReadInt32(), threads = input.ReadInt32();
            int warmup = input.ReadInt32(), average = input.ReadInt32(), stride = input.ReadInt32(), report = input.ReadInt32();
            int cutX = input.ReadInt32(), cutY = input.ReadInt32(), cutZ = input.ReadInt32();
            float tau = input.ReadSingle(), smag = input.ReadSingle(), ux = input.ReadSingle(), uz = input.ReadSingle();
            double cgx = input.ReadDouble(), cgy = input.ReadDouble(), cgz = input.ReadDouble();
            int cellCount = checked(nx * ny * nz);
            byte[] solid = input.ReadBytes(cellCount);
            if (solid.Length != cellCount || input.BaseStream.Position != input.BaseStream.Length) throw new InvalidDataException("Bad mask length");
            Stopwatch initClock = Stopwatch.StartNew();
            CruiseLbm grid = new CruiseLbm(nx, ny, nz, threads, solid, false, tau, smag, ux, uz, 0, cgx, cgy, cgz);
            initClock.Stop();
            Console.WriteLine("Initialized {0}x{1}x{2}, {3} threads, tau0={4:G9}, {5:F2}s", nx, ny, nz, threads, tau, initClock.Elapsed.TotalSeconds);
            int slicesTaken = 0;
            double[] slice = new double[4 * (nx * nz + nx * ny + ny * nz)];
            Stopwatch clock = Stopwatch.StartNew();
            double[] stats = new double[3], loads = new double[6];
            using (Process process = Process.GetCurrentProcess())
            using (StreamWriter history = new StreamWriter(Path.Combine(outputPath, "loads.csv")))
            using (StreamWriter checks = new StreamWriter(Path.Combine(outputPath, "checks.csv")))
            {
                history.WriteLine("step,Fx_lb,Fy_lb,Fz_lb,Mx_lb,My_lb,Mz_lb");
                checks.WriteLine("step,rho_min_lb,rho_max_lb,max_mach,elapsed_s,process_cpu_s,peak_working_set_MiB");
                for (int step = 1; step <= warmup + average; ++step)
                {
                    try { grid.Step(); }
                    catch (ArithmeticException error) { throw new ArithmeticException("At step " + step + ": " + error.Message, error); }
                    for (int axis = 0; axis < 6; ++axis) loads[axis] = grid.TotalLoad(axis);
                    history.WriteLine("{0},{1:R},{2:R},{3:R},{4:R},{5:R},{6:R}", step,
                                      loads[0], loads[1], loads[2], loads[3], loads[4], loads[5]);
                    if (step > warmup && (step - warmup - 1) % stride == 0)
                    {
                        grid.Slices(slice, cutX, cutY, cutZ);
                        ++slicesTaken;
                    }
                    if (step == 1 || step % report == 0 || step == warmup || step == warmup + average)
                    {
                        grid.Diagnostics(stats);
                        if (!(stats[0] > 0.65 && stats[1] < 1.35 && stats[2] < 0.35 * Math.Sqrt(3)))
                            throw new ArithmeticException("At step " + step + ": LBM stability guard on post-stream diagnostic");
                        process.Refresh();
                        checks.WriteLine("{0},{1:R},{2:R},{3:R},{4:R},{5:R},{6:R}", step, stats[0], stats[1], stats[2],
                                         clock.Elapsed.TotalSeconds, process.TotalProcessorTime.TotalSeconds, process.PeakWorkingSet64 / 1048576.0);
                        history.Flush(); checks.Flush();
                        Console.WriteLine("Step {0}/{1}: rho {2:F5}..{3:F5}, max Ma {4:F3}, {5:F2} MLUPS, {6:F1}s", step,
                                          warmup + average, stats[0], stats[1], stats[2],
                                          cellCount * (double)step / (1e6 * clock.Elapsed.TotalSeconds), clock.Elapsed.TotalSeconds);
                    }
                }
            }
            using (BinaryWriter output = new BinaryWriter(File.Create(Path.Combine(outputPath, "slices.bin"))))
            {
                output.Write(slicesTaken);
                foreach (double value in slice) output.Write(value / slicesTaken);
            }
        }
    }

    private static void SelfTest()
    {
        CruiseLbm uniform = new CruiseLbm(21, 13, 12, 4, new byte[21 * 13 * 12], false, 0.5002f, 0.16f, 0.06f, 0.01f, 0, 0, 0, 0);
        for (int step = 0; step < 100; ++step) uniform.Step();
        double uniformError = 0;
        for (int cell = 0; cell < uniform.cells; ++cell)
        {
            double rho, ux, uy, uz;
            uniform.Macros(cell, out rho, out ux, out uy, out uz);
            uniformError = Math.Max(uniformError, Math.Abs(rho - 1) + Math.Abs(ux - 0.06) + Math.Abs(uy) + Math.Abs(uz - 0.01));
        }
        if (uniformError > 2e-6) throw new Exception("Uniform flow test failed: " + uniformError);
        foreach (double value in uniform.rowLoads) if (value != 0) throw new Exception("Unexpected load without solids");

        byte[] block = new byte[14 * 12 * 12];
        for (int xpos = 4; xpos <= 7; ++xpos)
        for (int ypos = 5; ypos <= 8; ++ypos)
        for (int zpos = 4; zpos <= 6; ++zpos) block[(xpos * 12 + ypos) * 12 + zpos] = 1;
        CruiseLbm stationary = new CruiseLbm(14, 12, 12, 4, block, false, 0.5002f, 0.16f, 0, 0, 0, 6, 6, 6);
        CruiseLbm originalCg = new CruiseLbm(14, 12, 12, 4, block, false, 0.5002f, 0.16f, 0.06f, 0.01f, 0, 6, 6, 6);
        CruiseLbm shiftedCg = new CruiseLbm(14, 12, 12, 4, block, false, 0.5002f, 0.16f, 0.06f, 0.01f, 0, 6, 6, 8);
        stationary.Step(); originalCg.Step(); shiftedCg.Step();
        double zeroLoad = 0;
        for (int axis = 0; axis < 6; ++axis) zeroLoad = Math.Max(zeroLoad, Math.Abs(stationary.TotalLoad(axis)));
        double dragDirection = originalCg.TotalLoad(0), noseUp = originalCg.TotalLoad(4);
        double cgShiftError = Math.Abs(shiftedCg.TotalLoad(4) - (noseUp - 2 * dragDirection));
        if (zeroLoad > 1e-12 || dragDirection <= 0 || cgShiftError > 1e-12)
            throw new Exception("Stationary wall load, drag sign or moment about shifted CG failed");

        const int nx = 14, ny = 8, nz = 18;
        byte[] mask = new byte[nx * ny * nz];
        for (int cell = 0; cell < mask.Length; cell++) if (cell % nz == 0 || cell % nz == nz - 1) mask[cell] = 1;
        const float tau = 0.8f, accel = 0.0001f;
        CruiseLbm pipe = new CruiseLbm(nx, ny, nz, 4, mask, true, tau, 0, 0, 0, accel, 0, 0, 0);
        pipe.Step();
        double reflected = pipe.current[(2 * ny * nz + 2 * nz + 1) * Q + 14];
        double incident = Equilibrium(13, 1, accel, 0, 0);
        if (Math.Abs(reflected - incident) > 2e-12) throw new Exception("Halfway wall reflection test failed");
        for (int step = 1; step < 3500; ++step) pipe.Step();
        double profileError = 0, transverse = 0, peak = 0;
        for (int zpos = 1; zpos < nz - 1; ++zpos)
        {
            double rho, ux, uy, uz;
            pipe.Macros((2 * ny + 2) * nz + zpos, out rho, out ux, out uy, out uz);
            double distance = zpos - 0.5, height = nz - 2;
            double expected = accel * distance * (height - distance) / (2 * ((tau - 0.5) / 3));
            peak = Math.Max(peak, expected);
            profileError = Math.Max(profileError, Math.Abs(ux - expected));
            transverse = Math.Max(transverse, Math.Abs(uy) + Math.Abs(uz));
        }
        double drag = 0;
        for (int xpos = 0; xpos < nx; ++xpos) drag += pipe.rowLoads[xpos * 6];
        double loadError = Math.Abs(drag / (nx * ny * (nz - 2) * accel) - 1);
        if (profileError / peak > 0.025 || transverse > 1e-6 || loadError > 0.012)
            throw new Exception(String.Format("Poiseuille failed: relative peak-scaled profile error {0:G6}, transverse {1:G6}, load error {2:G6}", profileError / peak, transverse, loadError));
        Console.WriteLine("PASS uniform: error {0:G5}, no-solid load 0; halfway reflection error {1:G5}", uniformError, Math.Abs(reflected - incident));
        Console.WriteLine("PASS static wall load {0:G5}, positive Fx for +X flow, shifted-CG My error {1:G5}", zeroLoad, cgShiftError);
        Console.WriteLine("PASS periodic planar Poiseuille: relative peak-scaled profile error {0:P3}, max transverse u* {1:G5}, wall load error {2:P3}", profileError / peak, transverse, loadError);
    }

    private double TotalLoad(int axis)
    {
        double value = 0;
        for (int xpos = 0; xpos < nx; ++xpos) value += rowLoads[xpos * 6 + axis];
        return value;
    }

    private static int Main(string[] args)
    {
        CultureInfo.DefaultThreadCurrentCulture = CultureInfo.InvariantCulture;
        try
        {
            if (args.Length == 1 && args[0] == "self-test") SelfTest();
            else if (args.Length == 2) Run(args[0], args[1]);
            else throw new ArgumentException("Usage: cruise_lbm.exe self-test | input.bin output-directory");
            return 0;
        }
        catch (Exception error) { Console.Error.WriteLine(error); return 1; }
    }
}
