// C++20 numerical kernels. Caller owns all row-major buffers. No global
// mutable state, Python objects or allocations on the native hot path.
#include <math.h>
#include <stdint.h>

#ifdef _WIN32
#define API extern "C" __declspec(dllexport)
#else
#define API extern "C" __attribute__((visibility("default")))
#endif

API int power_kernel_abi() { return 12; }

// Rectilinear grid, last index fastest. All coordinates have been checked
// against the measured domain. A singleton or exact match costs one sample.
API int device_lookup(int dims, int count, const int* sizes, const double* axes,
                      const double* data, const double* queries, double* result) {
    if (dims<1 || dims>6 || count<1 || count>65536) return -1;
    int stride[6], base[6], n=1, offset=0;
    for (int d=dims-1; d>=0; --d) {
        if (sizes[d]<1 || sizes[d]>100000/n) return -1;
        stride[d]=n; n*=sizes[d];
    }
    for (int d=0; d<dims; ++d) { base[d]=offset; offset+=sizes[d]; }
    for (int k=0; k<count; ++k) {
        int indices[64]={0}, terms=1;
        double weights[64]={1.};
        for (int d=0; d<dims; ++d) {
            const double* axis=axes+base[d];
            const double x=queries[k*dims+d];
            int l=0, h=sizes[d]-1;
            if (!(x>=axis[0] && x<=axis[h])) return -2;
            while (l<h) {
                int mid=(l+h)/2;
                if (axis[mid]<x) l=mid+1; else h=mid;
            }
            if (axis[l]==x) {
                for (int j=0; j<terms; ++j) indices[j]+=l*stride[d];
                continue;
            }
            const double a=(x-axis[l-1])/(axis[l]-axis[l-1]);
            for (int j=0; j<terms; ++j) {
                indices[j]+=(l-1)*stride[d];
                indices[j+terms]=indices[j]+stride[d];
                weights[j+terms]=weights[j]*a;
                weights[j]*=1.-a;
            }
            terms*=2;
        }
        double y=0.;
        for (int j=0; j<terms; ++j) y+=weights[j]*data[indices[j]];
        result[k]=y;
    }
    return 0;
}

namespace {
constexpr int max_size = 64;
constexpr int max_rails = 6;
constexpr int max_cols = max_size + max_rails + 1;

inline double dot(const double* row, const double* v, int n) {
    double sum = 0.;
    for (int i=0; i<n; ++i) sum += row[i]*v[i];
    return sum;
}

// Call the scientific stack's BLAS. Keeping the reduction order matters
// when a small change to a current moves a diode switching boundary.
using Gemv = void (*)(char*,int*,int*,double*,const double*,int*,const double*,int*,double*,double*,int*);
using Gemm = void (*)(char*,char*,int*,int*,int*,double*,const double*,int*,const double*,int*,double*,double*,int*);
}

using Ddot = double (*)(int*,const double*,int*,const double*,int*);

// Horner evaluation for real SISO coefficients in descending powers of s.
// Keep the division scaled by the larger component of the denominator.
API int transfer_response(int nn, int nd, int count, const double* num,
        const double* den, const double* omega, double* result) {
    if (nn<1 || nd<1 || nn>65 || nd>65 || count<1 || count>8192) return -1;
    for (int k=0; k<count; ++k) {
        const double w=omega[k];
        double nr=num[0], ni=0., dr=den[0], di=0.;
        for (int i=1; i<nn; ++i) {
            const double re=num[i]-w*ni;
            ni=w*nr;
            nr=re;
        }
        for (int i=1; i<nd; ++i) {
            const double re=den[i]-w*di;
            di=w*dr;
            dr=re;
        }
        if (!isfinite(dr) || !isfinite(di) || (dr==0. && di==0.)) return 1;
        if (fabs(dr)>=fabs(di)) {
            const double r=di/dr, inv=1./(dr+di*r);
            if (inv==0.) return 1;
            result[2*k]=(nr+ni*r)*inv;
            result[2*k+1]=(ni-nr*r)*inv;
        } else {
            const double r=dr/di, inv=1./(di+dr*r);
            if (inv==0.) return 1;
            result[2*k]=(nr*r+ni)*inv;
            result[2*k+1]=(ni*r-nr)*inv;
        }
        if (!isfinite(result[2*k]) || !isfinite(result[2*k+1])) return 1;
    }
    return 0;
}

// Evaluate D+C*(jwI-T)^(-1)*B for a real Schur form T. Rows of X store
// real then imaginary parts, each contiguous over this frequency block.
// Solve one input at a time. Both rows of a conjugate pair must use the
// same unmodified RHS. A marginal pivot requests the direct solver.
API int schur_response(int n, int inputs, int outputs, int count,
        const double* t, const double* b, const double* c, const double* d,
        const double* omega, double* work, double* result) {
    if (n<1 || n>128 || inputs<1 || inputs>7 || outputs<1 || outputs>6 ||
            count<1 || count>256) return -1;
    const int stride=2*count;
    for (int input=0; input<inputs; ++input) {
        for (int end=n; end>0; ) {
            const int j=end-1;
            const bool pair=j>0 && t[j*n+j-1]!=0.;
            const int i=pair ? j-1 : j;
            for (int row=i; row<end; ++row) {
                double* y=work+stride*row;
                for (int f=0; f<count; ++f) {
                    y[f]=b[row*inputs+input];
                    y[count+f]=0.;
                }
                for (int col=end; col<n; ++col) {
                    const double gain=t[row*n+col];
                    if (gain==0.) continue;
                    const double* x=work+stride*col;
                    for (int k=0; k<stride; ++k) y[k]+=gain*x[k];
                }
            }
            double* x=work+stride*i;
            const double a=-t[i*n+i];
            if (!pair) {
                for (int f=0; f<count; ++f) {
                    const double w=omega[f], norm=a*a+w*w;
                    if (!(norm>1.e-280 && norm<1.e280)) return 1;
                    const double r=x[f], im=x[count+f], inv=1./norm;
                    x[f]=(a*r+w*im)*inv;
                    x[count+f]=(a*im-w*r)*inv;
                }
            } else {
                double* y=work+stride*j;
                const double u=t[i*n+j], v=t[j*n+i], h=-t[j*n+j];
                for (int f=0; f<count; ++f) {
                    const double w=omega[f];
                    const double dr=a*h-u*v-w*w, di=(a+h)*w;
                    const double norm=dr*dr+di*di;
                    if (!(norm>1.e-280 && norm<1.e280) ||
                            fabs(dr)+fabs(di)<1.e-9*(fabs(a*h)+fabs(u*v)+w*w)) return 1;
                    const double xr=x[f], xi=x[count+f], yr=y[f], yi=y[count+f];
                    const double r1=h*xr-w*xi+u*yr, i1=h*xi+w*xr+u*yi;
                    const double r2=a*yr-w*yi+v*xr, i2=a*yi+w*yr+v*xi;
                    const double inv=1./norm;
                    x[f]=(r1*dr+i1*di)*inv;
                    x[count+f]=(i1*dr-r1*di)*inv;
                    y[f]=(r2*dr+i2*di)*inv;
                    y[count+f]=(i2*dr-r2*di)*inv;
                }
            }
            end=i;
        }
        for (int out=0; out<outputs; ++out) {
            const int channel=out*inputs+input;
            double* z=result+stride*channel;
            for (int f=0; f<count; ++f) {
                z[2*f]=d[channel];
                z[2*f+1]=0.;
            }
            for (int k=0; k<n; ++k) {
                const double gain=c[out*n+k];
                if (gain==0.) continue;
                const double* x=work+stride*k;
                for (int f=0; f<count; ++f) {
                    z[2*f]+=gain*x[f];
                    z[2*f+1]+=gain*x[count+f];
                }
            }
        }
    }
    return 0;
}

// Reduce the complete step response at each port. Pair the rising and
// falling steps of ONE excitation before comparing Vpp across excitations.
API int step_extrema(int samples, int inputs, int outputs, const double* response,
        const double* dc, const double* voltage, const double* load,
        const double* rated, double* result, Gemv gemv) {
    if (samples<1 || samples>4096 || inputs<1 || inputs>max_rails ||
            outputs<1 || outputs>max_rails || !gemv) return -1;
    auto multiply = [&](const double* a, const double* x, double* y) {
        if (inputs==1) {
            for (int j=0; j<outputs; ++j) y[j]=a[j]*x[0];
        } else {
            char transpose='T';
            double alpha=1., beta=0.;
            int one=1;
            gemv(&transpose,&inputs,&outputs,&alpha,a,&inputs,x,&one,&beta,y,&one);
        }
    };
    bool invalid[max_rails]={};
    const int count=inputs+(inputs>1);
    for (int k=0; k<count; ++k) {
        double lo[max_rails], hi[max_rails];
        for (int j=0; j<outputs; ++j) { lo[j]=INFINITY; hi[j]=-INFINITY; }
        auto observe = [&](int j, double v) {
            if (!isfinite(v)) invalid[j]=true;
            if (v<lo[j]) lo[j]=v;
            if (v>hi[j]) hi[j]=v;
        };
        for (int direction=0; direction<2; ++direction) {
            const double start=direction ? .9 : .1, stop=direction ? .1 : .9;
            double initial[max_rails], delta[max_rails], base[max_rails], change[max_rails];
            for (int i=0; i<inputs; ++i) {
                const double active=(k==inputs || k==i) ? 1. : 0.;
                initial[i]=active*(start*rated[i]-load[i]);
                delta[i]=active*(stop-start)*rated[i];
            }
            multiply(dc,initial,base);
            multiply(dc,delta,change);
            for (int j=0; j<outputs; ++j) {
                base[j]+=voltage[j];
                observe(j,base[j]);
                observe(j,base[j]+change[j]);
            }
            for (int t=0; t<samples; ++t) {
                multiply(response+t*inputs*outputs,delta,change);
                for (int j=0; j<outputs; ++j) observe(j,base[j]+change[j]);
            }
        }
        for (int j=0; j<outputs; ++j) {
            double* row=result+3*j;
            if (!k || row[0]>lo[j]) row[0]=lo[j];
            if (!k || row[1]<hi[j]) row[1]=hi[j];
            if (!k || row[2]<hi[j]-lo[j]) row[2]=hi[j]-lo[j];
            if (invalid[j]) row[0]=NAN;
        }
    }
    return 0;
}

// A constant transition matrix applies to one 256-step portion of the
// original non-uniform time grid. All buffers are owned by this call's
// Python wrapper. state and scratch alternate; input snapshots are read-only.
API int load_step_block(int n, int inputs, int outputs, int samples,
        const double* transition, const double* c, const double* dc,
        double* state, double* scratch, double* trace, Gemv gemv, Gemm gemm, Ddot ddot) {
    if (n<1 || n>max_size || inputs<1 || inputs>max_rails ||
        outputs<1 || outputs>max_rails || samples!=256 || !gemv || !gemm || !ddot) return -1;
    char trans='T', normal='N';
    int one=1;
    double alpha=1., beta=0.;
    auto multiply = [&](const double* a, int rows, const double* b, double* out) {
        if (inputs==1 && rows==1) {
            *out=ddot(&n,a,&one,b,&one);
        } else if (inputs==1) {
            gemv(&trans,&n,&rows,&alpha,a,&n,b,&one,&beta,out,&one);
        } else if (rows==1) {
            gemv(&normal,&inputs,&n,&alpha,b,&inputs,a,&one,&beta,out,&one);
        } else {
            // Row-major A*B is column-major B^T*A^T.
            gemm(&normal,&normal,&inputs,&rows,&n,&alpha,b,&inputs,a,&n,&beta,out,&inputs);
        }
    };
    for (int i=0; i<samples; ++i) {
        multiply(transition,n,state,scratch);
        multiply(c,outputs,scratch,trace);
        for (int j=0; j<outputs*inputs; ++j) trace[j]+=dc[j];
        trace+=outputs*inputs;
        double* tmp=state;
        state=scratch;
        scratch=tmp;
    }
    return 0;  // 256 is even: the final state is in the first buffer.
}

// One fixed rectifier/bridge interval. The last state is the bridge voltage,
// preceded by optional primary-referred junction charge voltage. The caller
// keeps event detection, dense interpolation and error control in solve_ivp.
API int llc_rhs(int n, int size, const double* params, const double* x,
                double* y, Gemv gemv, Ddot ddot) {
    if (n<1 || n>max_size || !params || !x || !y || !gemv || !ddot) return -1;
    const double turns=params[0], lr=params[1], cr=params[2], lm=params[3],
        block=params[4], vf=params[5], rect_r=params[6], dv=params[7],
        cj=params[8], ceq=params[9], drive=params[10], resistance=params[11],
        rect=params[12], load=params[13], turns2=params[14];
    const bool slew=params[15]!=0.;
    if (size!=4+n+(cj!=0.) || (slew && ceq==0.)) return -2;
    const double *a=params+16, *b=a+n*n, *cv=b+n;
    int one=1;
    const double vl=(slew ? x[size-1] : drive)-x[1]-resistance*x[0];
    const double injection=turns*rect*(x[0]-x[2])-load;
    double vp;
    if (rect!=0.) {
        const double out=ddot(&n,cv,&one,x+3,&one)+dv*injection;
        vp=rect*turns*(out+block+vf)+turns2*rect_r*(x[0]-x[2]);
    } else {
        vp=cj!=0. ? x[3+n] : lm/(lr+lm)*vl;
    }
    y[0]=(vl-vp)/lr;
    y[1]=x[0]/cr;
    y[2]=vp/lm;
    char trans='T';
    double alpha=1., beta=0.;
    gemv(&trans,&n,&n,&alpha,a,&n,x+3,&one,&beta,y+3,&one);
    for (int i=0; i<n; ++i) y[3+i]+=b[i]*injection;
    if (cj!=0.) {
        y[3+n]=rect!=0. ? rect*turns*ddot(&n,cv,&one,y+3,&one)
                         +turns2*(rect_r+dv)*(y[0]-y[2]) : (x[0]-x[2])/cj;
    }
    y[size-1]=slew ? -x[0]/ceq : 0.;
    return 0;
}


// Piecewise affine LLC, zero rectifier junction charge. State in SI units:
// ir, vcr, im, independent output filter states, bridge, load step, unity.
// For each of 12 modes the caller supplies exp(A*h/2^j)-I and the two
// open-rectifier gap rows. Never interpolate through a switching boundary.
namespace llc {
constexpr int max_dim=24, levels=44, max_segments=36;
enum Bridge { on, high, low, slew };
enum Event { none, opened, pos, neg, upper, lower, release, cutoff };
struct State { double x[max_dim]; };

struct Flow {
    int n;
    double step;
    const double* table;

    State advance(const State& s, int level) const {
        State out{};
        const double* a=table+level*n*n;
        for (int i=0;i<n-2;++i) out.x[i]=s.x[i]+dot(a+i*n,s.x,n);
        out.x[n-2]=s.x[n-2];
        out.x[n-1]=1.;
        return out;
    }

    State at(State s, double dt) const {
        while (dt>=step) {
            s=advance(s,0);
            dt-=step;
        }
        double h=step;
        for (int i=1;i<levels && dt>0.;++i) {
            h*=.5;
            if (dt>=h) {
                s=advance(s,i);
                dt-=h;
            }
        }
        return s;
    }
};

struct Cycle {
    int n;
    const double *steps, *table, *gaps;
    double amp, dead, earliest, sense, ramp, threshold;
    bool capacitance, hybrid;

    int mode(int bridge,int rect) const { return 3*bridge+rect+1; }

    int initial(const State& s, int bridge) const {
        double diff=s.x[0]-s.x[2];
        if (fabs(diff)>2.e-8) return diff>0 ? 1 : -1;
        const double* gap=gaps+bridge*2*n;
        return int(dot(gap,s.x,n)>1.e-7)-int(dot(gap+n,s.x,n)>1.e-7);
    }

    Event event(const State& s, int bridge, int rect, double t) const {
        if (rect) {
            if (rect*(s.x[0]-s.x[2])<=0.) return opened;
        } else {
            const double* gap=gaps+bridge*2*n;
            if (dot(gap,s.x,n)>=0.) return pos;
            if (dot(gap+n,s.x,n)>=0.) return neg;
        }
        if (bridge==slew) {
            if (s.x[n-3]>=amp) return upper;
            if (s.x[n-3]<=-amp) return lower;
        } else if (bridge!=on && capacitance) {
            if ((bridge==high ? s.x[0] : -s.x[0])>=0.) return release;
        }
        if (bridge==on && hybrid && t>=earliest &&
                sense*s.x[1]+ramp*(t-dead)>=threshold) return cutoff;
        return none;
    }

    int run(State& s, double duration, double* trace, double* info) const {
        int bridge=!dead ? on : !capacitance ? (s.x[0]<=0 ? high : low)
                                            : (s.x[0]<0 ? slew : low);
        s.x[n-3]=bridge==on ? amp : -amp;
        int rect=initial(s,bridge);
        double residual=dead ? amp : capacitance ? 2*amp : 0.;
        double t=0.;
        int count=0, budget=32768;
        while (t<duration-1.e-13) {
            if (count>=max_segments) return -2;
            int m=mode(bridge,rect);
            Flow f{n,steps[bridge],table+m*n*n*levels};
            const double start=t, end=bridge==on ? duration : fmin(dead,duration);
            double* row=trace ? trace+count*(n+4) : nullptr;
            if (row) {
                row[0]=start; row[2]=rect; row[3]=bridge;
                for (int i=0;i<n;++i) row[4+i]=s.x[i];
            }
            Event hit=none;
            while (t<end) {
                if (--budget<0) return -3;
                const double h=fmin(f.step,end-t);
                const double next=h==end-t ? end : t+h;
                if (!(next>t)) return -3;
                State trial=h==f.step ? f.advance(s,0) : f.at(s,h);
                hit=next<start+1.e-13 ? none : event(trial,bridge,rect,next);
                if (hit==none) {
                    s=trial;
                    t=next;
                    continue;
                }
                // Binary search for the first active guard. A rejected
                // substep reuses the previous state, even for a clipped
                // final interval. Resolve simultaneous events by guard order.
                double right=next, sub=f.step;
                for (int j=1;j<levels;++j) {
                    sub*=.5;
                    double mid=t+sub;
                    if (mid>=right || mid<=t) continue;
                    State candidate=f.advance(s,j);
                    Event e=mid<start+1.e-13 ? none : event(candidate,bridge,rect,mid);
                    if (e!=none) {
                        hit=e;
                        right=mid;
                        trial=candidate;
                    } else {
                        t=mid;
                        s=candidate;
                    }
                }
                s=trial;
                t=right;
                break;
            }
            for (int i=0;i<n;++i) if (!isfinite(s.x[i])) return -4;
            if (row) row[1]=t;
            ++count;
            if (hit==cutoff) break;
            if (hit==opened) {
                s.x[2]=s.x[0];
                rect=initial(s,bridge)==-rect ? -rect : 0;
            } else if (hit==pos || hit==neg) rect=hit==pos ? 1 : -1;
            else if (hit==upper || hit==lower) {
                bridge=hit==upper ? high : low;
                s.x[n-3]=hit==upper ? amp : -amp;
            } else if (hit==release) bridge=slew;
            if (bridge!=on && t>=dead-1.e-13) {
                residual=!capacitance ? 0. : amp-(bridge==slew ? s.x[n-3] : bridge==low ? -amp : amp);
                bridge=on;
                s.x[n-3]=amp;
                rect=initial(s,bridge);
            }
        }
        info[0]=t;
        info[1]=fmax(0.,residual);
        info[2]=sense*s.x[1]+ramp*fmax(0.,t-dead);
        return count;
    }
};
}

API int llc_half(int n, const double* steps, const double* table, const double* gaps,
                 const double* p, double duration, int hybrid, double threshold,
                 double* x, double* trace, double* info) {
    using namespace llc;
    if (n<7 || n>max_dim || !(duration>0.) || !isfinite(duration)) return -1;
    for (int b=0;b<4;++b) if (!(steps[b]>0.)) return -1;
    State s{};
    for (int i=0;i<n;++i) s.x[i]=x[i];
    Cycle cycle{n,steps,table,gaps,p[0],p[1],p[2],p[3],p[4],threshold,p[5]>0.,hybrid!=0};
    int count=cycle.run(s,duration,trace,info);
    if (count>=0) for (int i=0;i<n-3;++i) x[i]=i<3 ? -s.x[i] : s.x[i];
    return count;
}

API int llc_dense(int n, double step, const double* table, const double* x,
                  int count, const double* times, double* output) {
    using namespace llc;
    if (n<7 || n>max_dim || count<0 || !(step>0.)) return -1;
    State s{};
    for (int i=0;i<n;++i) s.x[i]=x[i];
    Flow flow{n,step,table};
    for (int j=0;j<count;++j) {
        if (!(times[j]>=0.) || times[j]>step*32768) return -1;
        State trial=flow.at(s,times[j]);
        for (int i=0;i<n-2;++i) output[j*(n-2)+i]=trial.x[i];
    }
    return 0;
}

// Resolve the conducting set without changing the currents. A negative mask
// requests a missing inverse, 128 delegates ambiguous/cyclic sets to the
// original complementarity solver. Each matrix occupies 1+n*n doubles.
API int flyback_settle(int n, int seed, int on, double itol, double vtol,
        const double* table, const double* L, const double* r, const double* u,
        const double* current, Gemv gemv) {
    if (n<1 || n>max_rails+1 || seed<0 || seed>=(1<<n) || !gemv) return 129;
    int positive=on ? 1 : 0;
    for (int i=0; i<n; ++i) if (current[i]>itol) positive|=1<<i;
    int mask=seed|positive;
    bool seen[128]={};
    char transpose='T';
    int one=1;
    double alpha=1., beta=0.;
    for (int iter=0; iter<4*n+4 && !seen[mask]; ++iter) {
        seen[mask]=true;
        double drive[7], local[7], slope[7]={}, induced[7];
        int m=0, indices[7];
        if (mask) {
            const double* row=table+mask*(1+n*n);
            if (!row[0]) return -mask;
            for (int j=0; j<n; ++j) if (mask&(1<<j)) {
                indices[m]=j;
                drive[m++]=u[j]-r[j]*current[j];
            }
            gemv(&transpose,&m,&m,&alpha,row+1,&m,drive,&one,&beta,local,&one);
            int drop=-1;
            for (int i=0; i<m; ++i) {
                const int j=indices[i];
                slope[j]=local[i];
                if (!isfinite(local[i])) return 128;
                if (!(positive&(1<<j)) && slope[j]<-1.e-7) {
                    if (drop>=0 && slope[j]==slope[drop]) return 128;
                    if (drop<0 || slope[j]<slope[drop]) drop=j;
                }
            }
            if (drop>=0) { mask&=~(1<<drop); continue; }
        }
        gemv(&transpose,&n,&n,&alpha,L,&n,slope,&one,&beta,induced,&one);
        int add=-1;
        for (int j=0; j<n; ++j) if (!(mask&(1<<j))) {
            if (!isfinite(induced[j])) return 128;
            if (induced[j]<u[j]-vtol &&
                (add<0 || induced[j]-u[j]<induced[add]-u[add])) add=j;
        }
        if (add<0) return mask;
        mask|=1<<add;
    }
    return 128;
}

// All conducting windings at a trial time during flyback commutation.
// Reuse the modal coordinates of the interval. A zero eigenvalue is a
// lossless mode with a linear current ramp, including at t=0.
static void trial_currents(int m, double t,
        const double* eigen, const double* q, const double* g,
        const double* basis, const double* back, const double* exp_z,
        const double* expm1_z, Gemv gemv, double* result) {
    double modal[7], projected[7];
    for (int i=0; i<m; ++i) {
        const double z=eigen[i]*t;
        const double f=fabs(z)<1.e-4 ? t*(1.-z/2.+z*z/6.-z*z*z/24.)
                                     : -expm1_z[i]/eigen[i];
        modal[i]=q[i]*exp_z[i]+g[i]*f;
    }
    char transpose='T';
    int one=1;
    double alpha=1., beta=0.;
    gemv(&transpose,&m,&m,&alpha,basis,&m,modal,&one,&beta,projected,&one);
    gemv(&transpose,&m,&m,&alpha,back,&m,projected,&one,&beta,result,&one);
}

API double flyback_trial_current(int m, int row, double t,
        const double* eigen, const double* q, const double* g,
        const double* basis, const double* back, const double* exp_z,
        const double* expm1_z, Gemv gemv) {
    if (m<1 || m>max_rails+1 || row<0 || row>=m || t<0. || !gemv) return NAN;
    double result[7];
    trial_currents(m,t,eigen,q,g,basis,back,exp_z,expm1_z,gemv,result);
    return result[row];
}

// Recheck both sides of a candidate event with the same BLAS order as
// the Python path. Only conducting windings have non-zero di/dt.
API int flyback_constraints(int n, int m, double t,
        const double* eigen, const double* q, const double* g,
        const double* basis, const double* back, const double* exp_z,
        const double* expm1_z, Gemv gemv, const int32_t* active,
        const double* inverse, const double* L, const double* r, const double* u,
        double* result) {
    if (m<1 || m>n || n>max_rails+1 || !isfinite(t) || t<0. || !gemv) return -1;
    trial_currents(m,t,eigen,q,g,basis,back,exp_z,expm1_z,gemv,result);
    double drive[7], local[7], slope[7]={};
    for (int i=0; i<m; ++i) {
        const int j=active[i];
        if (j<0 || j>=n) return -1;
        drive[i]=u[j]-r[j]*result[i];
    }
    char transpose='T';
    double alpha=1., beta=0.;
    int one=1;
    gemv(&transpose,&m,&m,&alpha,inverse,&m,drive,&one,&beta,local,&one);
    for (int i=0; i<m; ++i) slope[active[i]]=local[i];
    double* slack=result+m;
    gemv(&transpose,&n,&n,&alpha,L,&n,slope,&one,&beta,slack,&one);
    for (int j=0; j<n; ++j) slack[j]-=u[j];
    return 0;
}

// Analytical RL endpoint and transferred charge share the same modes.
// exp and expm1 come from NumPy just as in the original root evaluator.
API int flyback_end(int m, double t, const double* eigen, const double* q,
        const double* g, const double* basis, const double* back, const double* exp_z,
        const double* expm1_z, Gemv gemv, double* result) {
    if (m<1 || m>max_rails+1 || !isfinite(t) || t<0. || !gemv) return -1;
    double modal[2][7], projected[7];
    for (int i=0; i<m; ++i) {
        const double z=eigen[i]*t;
        double f, h;
        if (fabs(z)<1.e-4) {
            const double z2=z*z, z3=z2*z;
            f=t*(1.-z/2.+z2/6.-z3/24.);
            h=t*t*(.5-z/6.+z2/24.-z3/120.);
        } else {
            f=-expm1_z[i]/eigen[i];
            h=(t-f)/eigen[i];
        }
        modal[0][i]=q[i]*exp_z[i]+g[i]*f;
        modal[1][i]=q[i]*f+g[i]*h;
    }
    char transpose='T';
    int one=1;
    double alpha=1., beta=0.;
    for (int j=0; j<2; ++j) {
        gemv(&transpose,&m,&m,&alpha,basis,&m,modal[j],&one,&beta,projected,&one);
        gemv(&transpose,&m,&m,&alpha,back,&m,projected,&one,&beta,result+j*m,&one);
    }
    return 0;
}

// The first interval that may contain a diode transition. Return one-based
// grid index (0 = none). Python rechecks the bracket and solves the root.
// Guard near cancellation in L*di/dt prevents dropping marginal crossings.
API int flyback_bracket(int total, int m, int on, double itol, double vtol,
        const int32_t* active, const double* times, const double* eigen,
        const double* q, const double* g, const double* basis, const double* back,
        const double* inverse, const double* L, const double* r, const double* u) {
    if (m<1 || m>total || total>max_rails+1) return -1;
    bool conducting[7]={};
    for (int i=0; i<m; ++i) {
        if (active[i]<0 || active[i]>=total) return -1;
        conducting[active[i]]=true;
    }
    for (int k=1; k<=12; ++k) {
        const double t=times[k];
        double modal[7], projected[7], drive[7], slope[7];
        for (int i=0; i<m; ++i) {
            const double z=eigen[i]*t;
            const double f=fabs(z)<1.e-4 ? t*(1.-z/2.+z*z/6.-z*z*z/24.)
                                         : -expm1(-z)/eigen[i];
            modal[i]=q[i]*exp(-z)+g[i]*f;
        }
        for (int i=0; i<m; ++i) projected[i]=dot(basis+i*m,modal,m);
        for (int i=0; i<m; ++i) {
            const int j=active[i];
            const double current=dot(back+i*m,projected,m);
            if (!isfinite(current) || (!(on && j==0) && current<=-0.5*itol)) return k;
            drive[i]=u[j]-r[j]*current;
        }
        for (int i=0; i<m; ++i) slope[i]=dot(inverse+i*m,drive,m);
        for (int j=0; j<total; ++j) if (!conducting[j]) {
            double v=0., scale=fabs(u[j]);
            for (int i=0; i<m; ++i) {
                const double term=L[j*total+active[i]]*slope[i];
                v+=term;
                scale+=fabs(term);
            }
            if (!isfinite(v) || v-u[j]<=-0.5*vtol+1.e-12*scale) return k;
        }
    }
    return 0;
}

namespace {
// The host owns NumPy's version-checked ufunc capsules and SciPy's Brent
// callback for this call. Reusing those operations keeps narrow pulse roots
// on the same side of solver tolerances as the detailed waveform path.
using Strided = int (*)(void*, char* const*, const intptr_t*, const intptr_t*, void*);
struct UnaryLoop {
    Strided apply;
    void *context, *aux;
    int run(int m, double* x, double* y) const {
        char* data[]={reinterpret_cast<char*>(x),reinterpret_cast<char*>(y)};
        const intptr_t dims[]={m}, strides[]={sizeof(double),sizeof(double)};
        return apply(context,data,dims,strides,aux);
    }
};
struct ZeroResult { int calls, iterations, error; double root; };
using Brent = double (*)(double (*)(double,void*),double,double,void*,double,double,int,ZeroResult*);

// All data for one conducting set. No callback crosses into Python. The
// precomputed winding matrices are compact row-major blocks for this mask.
struct WindingWindow {
    int n, m;
    int32_t active[7];
    double q[7], g[7], ez[7], em1[7];
    const double *eigen, *basis, *back, *inverse, *L, *r, *u;
    Gemv gemv;
    const UnaryLoop *exp_fn, *expm1_fn;
    double itol, vtol;
    bool failed;

    void prepare(int mask, const double* flow, const double* current) {
        m=0;
        double ia[7], ua[7], tmp[7];
        for (int j=0; j<n; ++j) if (mask & (1<<j)) {
            active[m]=j;
            ia[m]=current[j];
            ua[m++]=u[j];
        }
        eigen=flow;
        const double* chol=eigen+m;
        const double* cinv=chol+m*m;
        basis=cinv+m*m;
        back=basis+m*m;
        char trans='T', normal='N';
        int one=1;
        double alpha=1., beta=0.;
        // Row-major C^T and basis^T are non-transposed in column-major BLAS.
        gemv(&normal,&m,&m,&alpha,chol,&m,ia,&one,&beta,tmp,&one);
        gemv(&normal,&m,&m,&alpha,basis,&m,tmp,&one,&beta,q,&one);
        gemv(&trans,&m,&m,&alpha,cinv,&m,ua,&one,&beta,tmp,&one);
        gemv(&normal,&m,&m,&alpha,basis,&m,tmp,&one,&beta,g,&one);
    }

    bool exponential(double t) {
        double z[7];
        for (int i=0; i<m; ++i) z[i]=-eigen[i]*t;
        if (exp_fn->run(m,z,ez) || expm1_fn->run(m,z,em1)) failed=true;
        return !failed;
    }

    bool constraints(double t, double* out) {
        if (!exponential(t) || flyback_constraints(n,m,t,eigen,q,g,basis,back,ez,em1,
                gemv,active,inverse,L,r,u,out)) return false;
        for (int k=0; k<m+n; ++k) if (!isfinite(out[k])) return false;
        return true;
    }

    double initial_slope(const double* current, int row) {
        double rhs[7], slope[7], alpha=1., beta=0.;
        int one=1;
        char trans='T';
        for (int k=0; k<m; ++k) {
            const int j=active[k];
            rhs[k]=u[j]-r[j]*current[j];
        }
        gemv(&trans,&m,&m,&alpha,inverse,&m,rhs,&one,&beta,slope,&one);
        return slope[row];
    }

    // row < m: diode current. row >= m: open winding voltage slack.
    struct Root {
        WindingWindow* w;
        int row;
        bool narrow;
        double lo,hi,flo,fhi;
    };
    static double residual(double t, void* data) {
        const Root& p=*static_cast<Root*>(data);
        auto& w=*p.w;
        if (t==p.lo) return p.flo;
        if (t==p.hi) return p.fhi;
        double v[14];
        if (p.row>=w.m) {
            if (w.constraints(t,v)) return v[p.row]+w.vtol;
            w.failed=true;
            return NAN;
        }
        if (!w.exponential(t)) return NAN;
        trial_currents(w.m,t,w.eigen,w.q,w.g,w.basis,w.back,w.ez,w.em1,w.gemv,v);
        if (!isfinite(v[p.row])) w.failed=true;
        return p.narrow ? v[p.row]/t : v[p.row];
    }

    // Select the first physical event, preserving the current-before-slack
    // order for exact ties. The coarse bracket only skips certified samples.
    bool locate(int mask, int on, const double* current, double tol, Brent brent,
                double& dt, int& event) {
        double grid[13];
        for (int k=0; k<12; ++k) grid[k]=k*(dt/12.);
        grid[12]=dt;
        int k=flyback_bracket(n,m,on,itol,vtol,active,grid,eigen,q,g,basis,back,inverse,L,r,u);
        if (k<=0) return k==0;
        double endpoints[2][14];
        if (!constraints(grid[k-1],endpoints[(k-1)%2])) return false;
        for (; k<=12; ++k) {
            const double* prev=endpoints[(k-1)%2];
            double* next=endpoints[k%2];
            if (!constraints(grid[k],next)) return false;
            for (int i=0; i<m+n; ++i) {
                const bool opening=i<m;
                const int j=opening ? active[i] : i-m;
                if (opening ? ((on && j==0) || next[i]>=-itol)
                            : ((mask&(1<<j)) || next[i]>=-vtol)) continue;
                const double shift=opening ? 0. : vtol;
                Root p{this,i,false,grid[k-1],grid[k],prev[i]+shift,next[i]+shift};
                if (opening && p.lo==0. && current[j]==0.) {
                    // A short pulse starts at zero; the physical root is the
                    // later zero of i(t)/t, with its right derivative at t=0.
                    p.narrow=true;
                    p.flo=initial_slope(current,i);
                    p.fhi/=p.hi;
                }
                double when=p.lo;
                if (p.flo>0.) {
                    ZeroResult result{};
                    when=brent(residual,p.lo,p.hi,&p,tol,4.*0x1p-52,100,&result);
                    if (failed || result.error || !isfinite(when)) return false;
                }
                if (!event || when<dt) {
                    dt=when;
                    event=opening ? -(1<<j) : (1<<j);
                }
            }
            if (event) break;
        }
        return true;
    }
};
} // namespace

// Compact phase for the repeated fixed-frequency residual and difference
// probes. A missing matrix requests lazy factorization in the host. Nothing
// is committed until this whole phase succeeds. Keep the detailed solver
// for final RMS, time traces and ambiguous complementarity decisions.
API int flyback_phase(int n, int on, double duration, double min_dt, double itol,
        double vtol, const double* inv_table, const double* flows, const double* L,
        const double* r, const double* u, double* state, Gemv gemv, Brent brent,
        const UnaryLoop* exp_fn, const UnaryLoop* expm1_fn) {
    if (n<2 || n>7 || !isfinite(duration) || duration<0. || !(min_dt>0.) ||
        !gemv || !brent || !exp_fn || !expm1_fn) return -1;
    const int masks=1<<n;
    WindingWindow w{};
    w.n=n; w.L=L; w.r=r; w.u=u;
    w.gemv=gemv; w.exp_fn=exp_fn; w.expm1_fn=expm1_fn;
    w.itol=itol; w.vtol=vtol;
    double current[7], charge[7], peak=state[2*n], elapsed=0.;
    for (int j=0; j<n; ++j) {
        current[j]=state[j];
        charge[j]=state[n+j];
    }
    int seed=0;
    for (int step=0; step<80; ++step) {
        double dt=duration-elapsed;
        if (dt>min_dt) {
            int mask=flyback_settle(n,seed,on,itol,vtol,inv_table,L,r,u,current,gemv);
            if (mask<0) return -mask;
            if (mask==128) return -2; // requires reference tie handling
            if (mask>=masks) return -1;
            if (mask) {
                const double* flow=flows+mask*(1+n+4*n*n);
                if (!flow[0]) return masks+mask;
                w.inverse=inv_table+mask*(1+n*n)+1;
                w.prepare(mask,flow+1,current);
                int event=0;
                if (!w.locate(mask,on,current,min_dt,brent,dt,event)) return -3;
                if (dt>min_dt) {
                    double end[14];
                    if (!w.exponential(dt) || flyback_end(w.m,dt,w.eigen,w.q,w.g,
                            w.basis,w.back,w.ez,w.em1,gemv,end)) return -3;
                    if (on) peak=end[0];
                    for (int j=0; j<n; ++j) current[j]=0.;
                    for (int i=0; i<w.m; ++i) {
                        if (!isfinite(end[i]) || !isfinite(end[w.m+i])) return -3;
                        if (end[i]<-1.e-6) return -4;
                        current[w.active[i]]=end[i]<itol ? 0. : end[i];
                        charge[w.active[i]]+=end[w.m+i];
                    }
                    elapsed+=dt;
                }
                if (event) {
                    seed=event<0 ? mask & ~(-event) : mask|event;
                    if (event<0) for (int j=0; j<n; ++j)
                        if ((1<<j)==-event) current[j]=0.;
                    continue;
                }
            } else {
                for (int j=0; j<n; ++j) current[j]=0.;
            }
        }
        for (int j=0; j<n; ++j) {
            state[j]=current[j];
            state[n+j]=charge[j];
        }
        state[2*n]=peak;
        return 0;
    }
    return -5;
}

// state = {completed ticks, conduction mask}. A positive return requests
// a missing operator (mask + 1). Only completed ticks are committed, so
// a cache miss can safely replay the current tick, including its seen set.
API int forward_advance(int n, int size, int end, int32_t* state, double h, double hd,
        const uintptr_t* operators, const double* threshold, const double* input_drive,
        double* x, double* integral, double* jac, double* charge, double* trace,
        Gemv gemv, Gemm gemm) {
    if (n<1 || n>max_rails || size<6*n+7 || size>max_size ||
        state[0]<0 || state[0]>end || (jac && !charge) || !gemv || !gemm) return -1;
    const int nodes=2*n+2, base=2*n+1;
    int cols=size+n+1, one=1;
    char normal='N', transpose='T';
    double alpha=1., beta=0., derivative[max_size];
    auto multiply = [&](const double* matrix, const double* vector, double* out) {
        gemv(&transpose,&size,&size,&alpha,matrix,&size,vector,&one,&beta,out,&one);
    };
    double next[max_size], updated_jac[max_size*max_cols], rhs[max_size];
    for (; state[0]<end; ++state[0]) {
        int mask=state[1], seen[24];
        if (mask<0 || mask>=(1<<nodes)) return -1;
        const double *flow=nullptr, *q=nullptr, *inv=nullptr, *a=nullptr, *b=nullptr;
        for (int attempt=0; ; ++attempt) {
            if (attempt==24) return -2;
            flow=reinterpret_cast<const double*>(operators[mask]);
            if (!flow) return mask+1;
            q=flow+size*size;
            const double *drive=q+size*n, *c=drive+size;
            inv=c+size; a=inv+size*size; b=a+size*size;
            multiply(flow,x,next);
            for (int i=0; i<size; ++i) {
                next[i]=next[i]+drive[i]+c[i];
                if (!isfinite(next[i])) return -3;
            }
            int updated=mask;
            double changed=0.;
            for (int i=0; i<nodes; ++i) {
                double drop;
                if (i==1) drop=next[base+i];
                else if (i>=2 && !(i&1)) drop=next[base+i]-next[base+i+1];
                else drop=-next[base+i];
                drop-=threshold[i];
                if (fabs(drop)<1.e-9) continue;
                const int bit=1<<i;
                if (drop>0.) updated|=bit;
                else updated&=~bit;
                if (((updated^mask)&bit) && fabs(drop)>changed) changed=fabs(drop);
            }
            if (updated==mask) break;
            bool repeated=false;
            for (int j=0; j<attempt; ++j) if (seen[j]==updated) repeated=true;
            if (repeated && changed<1.e-7) break;
            seen[attempt]=mask;
            mask=updated;
        }
        if (jac) {
            // Row-major (flow @ jac) transposes to jac.T @ flow.T.
            gemm(&normal,&normal,&cols,&size,&size,&alpha,jac,&cols,flow,&size,&beta,updated_jac,&cols);
            multiply(a,next,rhs);
            for (int i=0; i<size; ++i) rhs[i]=rhs[i]+b[i]+input_drive[i];
            multiply(inv,rhs,derivative);
            for (int i=0; i<size; ++i) {
                for (int j=0; j<n; ++j) updated_jac[i*cols+size+j]+=q[i*n+j];
                updated_jac[(i+1)*cols-1]+=hd*derivative[i];
            }
        }
        for (int i=0; i<n; ++i) {
            const int row=n+1+i;
            integral[i]+=h*(x[row]+next[row])/2.;
            if (!jac) continue;
            for (int j=0; j<cols; ++j)
                charge[i*cols+j]+=h*(jac[row*cols+j]+updated_jac[row*cols+j])/2.;
            charge[(i+1)*cols-1]+=hd*(x[row]+next[row])/2.;
        }
        if (jac) for (int j=0; j<size*cols; ++j) jac[j]=updated_jac[j];
        for (int i=0; i<size; ++i) {
            x[i]=next[i];
            if (trace) trace[state[0]*size+i]=next[i];
        }
        state[1]=mask;
    }
    return 0;
}
