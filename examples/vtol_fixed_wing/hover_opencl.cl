kernel void advance_hover(global const float *old, global float *next, global const uint *mask,
                          global const int *delta, global const float *source_z,
                          int nx, int ny, int nz, float ramp, float tau0, float smag,
                          global int *invalid) {
    int index = get_global_id(0), yz = ny*nz, count = nx*yz;
    if (index >= count) return;
    uint tag = mask[index];
    if (tag == 0xffffffffU) return;
    if (tag >= 0x40000000U) {
        int span = (index % yz)/nz;
        int inner = clamp(index/yz,1,nx-2)*yz + clamp(span,1,ny-2)*nz + clamp(index%nz,1,nz-2);
        float3 u = sample_velocity(old,count,inner,0.f);
        float base = -1.5f*dot(u,u);
        for (int q = 0; q < 19; ++q) {
            float projection = dot(u,(float3)(cx[q],cy[q],cz[q]));
            next[q*count+index] = weight[q]*(base + 3.f*projection + 4.5f*projection*projection);
        }
        return;
    }
    collide(old,next,delta,index,count,tag,tau0,smag,ramp*source_z[index],invalid);
}

kernel void sample_hover(global const float *pop, global const float *previous, global const int *points,
                         global const uint *mask, global const float *source_z, global float4 *sums,
                         int count, int point_count) {
    int index = get_global_id(0);
    if (index >= point_count) return;
    int cell = points[index];
    if (mask[cell] == 0xffffffffU) return;
    float force = source_z[cell];
    sums[index] += velocity_sample_pair(sample_velocity(pop,count,cell,force),
                                        sample_velocity(previous,count,cell,force));
}
