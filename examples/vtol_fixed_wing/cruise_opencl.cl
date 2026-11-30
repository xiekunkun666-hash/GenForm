constant int cx[19] = {0,1,-1,0,0,0,0,1,-1,1,-1,1,-1,1,-1,0,0,0,0};
constant int cy[19] = {0,0,0,1,-1,0,0,1,-1,-1,1,0,0,0,0,1,-1,1,-1};
constant int cz[19] = {0,0,0,0,0,1,-1,0,0,0,0,1,-1,-1,1,1,-1,-1,1};
constant float weight[19] = {1.f/3,1.f/18,1.f/18,1.f/18,1.f/18,1.f/18,1.f/18,
    1.f/36,1.f/36,1.f/36,1.f/36,1.f/36,1.f/36,1.f/36,1.f/36,1.f/36,1.f/36,1.f/36,1.f/36};

inline int opposite(int direction) { return direction + ((direction & 1) ? 1 : -1); }

inline float equilibrium(int direction, float ux, float uz) {
    float projection = cx[direction]*ux + cz[direction]*uz;
    return weight[direction]*(3*projection + 4.5f*projection*projection - 1.5f*(ux*ux + uz*uz));
}

kernel void initialize(global float *pop, int count, float ux, float uz) {
    int index = get_global_id(0);
    if (index >= count) return;
    for (int q = 0; q < 19; q++) pop[q*count+index] = equilibrium(q, ux, uz);
}

inline void collide(global const float *old, global float *next, global const int *delta,
                    int index, int count, uint tag, float tau0, float smag, float force_z,
                    global int *invalid) {
    float mass = 0, mx = 0, my = 0, mz = 0, pxx = 0, pyy = 0, pzz = 0, pxy = 0, pxz = 0, pyz = 0;
    for (int q = 0; q < 19; ++q) {
        int local_wall = (tag >> q) & 1;
        float pop = local_wall ? old[opposite(q)*count+index] : old[q*count+index-delta[q]];
        float x = cx[q], y = cy[q], z = cz[q];
        mass += pop; mx += pop*x; my += pop*y; mz += pop*z;
        pxx += pop*x*x; pyy += pop*y*y; pzz += pop*z*z;
        pxy += pop*x*y; pxz += pop*x*z; pyz += pop*y*z;
    }
    float density = 1+mass, inverse = 1/density;
    float ux = mx*inverse, uy = my*inverse, uz = mz*inverse;
    float forced_uz = uz + force_z*inverse;
    float speed2 = ux*ux+uy*uy+forced_uz*forced_uz;
    if (!(density > .65f && density < 1.35f && speed2 < .1225f)) {
        atomic_or(invalid, 1); return;
    }
    float pressure = mass / 3.f;
    pxx -= pressure+density*ux*ux; pyy -= pressure+density*uy*uy; pzz -= pressure+density*uz*uz;
    pxy -= density*ux*uy; pxz -= density*ux*uz; pyz -= density*uy*uz;
    float norm = sqrt(2*(pxx*pxx+pyy*pyy+pzz*pzz)+4*(pxy*pxy+pxz*pxz+pyz*pyz));
    float tau = .5f*(tau0+sqrt(tau0*tau0+smag*norm*inverse));
    float scale = 4.5f*(1-1/tau), base = mass-1.5f*density*speed2;
    float trace = (pxx+pyy+pzz)/3.f;
    for (int q = 0; q < 19; ++q) {
        float x = cx[q], y = cy[q], z = cz[q];
        float dot = x*ux+y*uy+z*forced_uz;
        float stress = x*x*pxx+y*y*pyy+z*z*pzz+2*(x*y*pxy+x*z*pxz+y*z*pyz)-trace;
        next[q*count+index] = weight[q]*(base+density*(3*dot+4.5f*dot*dot)+scale*stress);
    }
}

kernel void advance(global const float *old, global float *next, global const uint *mask,
                    global const int *delta, int nx, int ny, int nz, float ux0, float uz0,
                    float tau0, float smag, global int *invalid) {
    int index = get_global_id(0), yz = ny*nz, count = nx*yz;
    if (index >= count) return;
    uint tag = mask[index];
    if (tag == 0xffffffffU) return;
    if (tag == 0x40000000U || tag == 0x80000000U) {
        for (int q = 0; q < 19; ++q)
            next[q*count+index] = tag == 0x80000000U ? old[q*count+index-yz] : equilibrium(q, ux0, uz0);
        return;
    }
    collide(old, next, delta, index, count, tag, tau0, smag, 0.f, invalid);
}

kernel void link_forces(global const float *pop, global const float *previous, global const int2 *links,
                        global float4 *force, int count, int link_count) {
    int index = get_global_id(0);
    if (index >= link_count) return;
    int2 link = links[index];
    int q = link.y;
    int position = q*count+link.x;
    float impulse = pop[position] + previous[position];
    force[index] = (float4)(impulse*cx[q], impulse*cy[q], impulse*cz[q], 0);
}

inline float3 sample_velocity(global const float *pop, int count, int cell, float force_z) {
    float rho = 1.f;
    float3 momentum = (float3)(0.f, 0.f, -.5f*force_z);
    for (int q = 0; q < 19; ++q) {
        float val = pop[q*count+cell];
        rho += val;
        momentum += val*(float3)(cx[q],cy[q],cz[q]);
    }
    return momentum/rho;
}

inline float4 velocity_sample_pair(float3 current, float3 previous) {
    return .5f*(float4)(current + previous, dot(current,current) + dot(previous,previous));
}

kernel void sample(global const float *pop, global const float *previous, global const int *points,
                   global const uint *mask, global float4 *sums, int count, int point_count) {
    int index = get_global_id(0);
    if (index >= point_count) return;
    int cell = points[index];
    if (mask[cell] == 0xffffffffU) return;
    sums[index] += velocity_sample_pair(sample_velocity(pop,count,cell,0.f),
                                        sample_velocity(previous,count,cell,0.f));
}

kernel void diagnostics(global const float *pop, global const uint *mask, global float4 *blocks,
                        int count) {
    int group = get_global_id(0), first = group*256;
    if (first >= count) return;
    float low = 2.f, high = 0.f, max_speed = 0.f;
    for (int cell = first; cell < min(count, first+256); ++cell) {
        if (mask[cell] == 0xffffffffU) continue;
        float rho = 1.f;
        float3 momentum = (float3)(0);
        for (int q = 0; q < 19; ++q) {
            float val = pop[q*count+cell];
            rho += val;
            momentum += val*(float3)(cx[q],cy[q],cz[q]);
        }
        low = min(low, rho); high = max(high, rho);
        max_speed = max(max_speed, dot(momentum,momentum)/(rho*rho));
    }
    blocks[group] = (float4)(low,high,max_speed,0);
}
