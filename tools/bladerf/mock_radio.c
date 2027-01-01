/* Stand-in symbols for offline tests. Never linked against a radio library. */
#include <libbladeRF.h>
#include <assert.h>
#include <string.h>
#include <stdio.h>
#include <time.h>
#include <math.h>
#define IS(s) (getenv("FAULT") && !strcmp(getenv("FAULT"),s))
#define CH assert(ch==BLADERF_CHANNEL_RX(0))
static uint64_t fc, ts;
static int count, attached, enabled, probe, phase, token;
static unsigned rate;
static double seconds;
static bladerf_xb200_filter bank;
int fake_time(clockid_t id, struct timespec *t) {
    t->tv_sec=(time_t)seconds; t->tv_nsec=(long)((seconds-t->tv_sec)*1e9); return 0;
}
int bladerf_open(struct bladerf **d,const char *s){
    assert(!strcmp(s,"*:serial=0123456789abcdef0123456789abcdef"));
    *d=(struct bladerf *)&token; phase=getenv("AFTER")?2:0; return 0;
}
void bladerf_close(struct bladerf *d){assert(!enabled);}
const char *bladerf_strerror(int code){return "mock failure";}
int bladerf_get_devinfo(struct bladerf *d,struct bladerf_devinfo *i){
    strcpy(i->serial,IS("serial")?"xx":"0123456789abcdef0123456789abcdef");
    i->usb_bus=1;i->usb_addr=2;return 0;
}
const char *bladerf_get_board_name(struct bladerf *d){return IS("micro")?"bladerf2":"bladerf1";}
int bladerf_get_fpga_size(struct bladerf *d,bladerf_fpga_size *v){*v=IS("x40")?40:115;return 0;}
bladerf_dev_speed bladerf_device_speed(struct bladerf *d){return IS("slow")?1:2;}
void bladerf_version(struct bladerf_version *v){v->major=2;v->minor=6;v->patch=0;}
int bladerf_fw_version(struct bladerf *d,struct bladerf_version *v){bladerf_version(v);return IS("fw")?-1:0;}
int bladerf_is_fpga_configured(struct bladerf *d){return !IS("missing");}
int bladerf_fpga_version(struct bladerf *d,struct bladerf_version *v){bladerf_version(v);return 0;}
int bladerf_get_fpga_source(struct bladerf *d,bladerf_fpga_source *s){*s=2;return 0;}
int bladerf_get_smb_mode(struct bladerf *d,bladerf_smb_mode *s){
    *s=IS("input")?2:IS("output")?1:attached?3:0;return IS("smb")?-1:0;
}
int bladerf_get_vctcxo_tamer_mode(struct bladerf *d,bladerf_vctcxo_tamer_mode *t){
    probe++;*t=(IS("changed")&&probe==3)||IS("pps")?1:phase;return IS("tamer")?-1:0;
}
int bladerf_expansion_attach(struct bladerf *d,bladerf_xb x){
    assert(x==BLADERF_XB_200 && probe==1); attached=1;return 0;
}
int bladerf_xb200_set_filterbank(struct bladerf *d,bladerf_channel ch,bladerf_xb200_filter f){
    CH;bank=f;return 0;
}
int bladerf_xb200_get_filterbank(struct bladerf *d,bladerf_channel ch,bladerf_xb200_filter *f){
    CH;*f=IS("filter")?3:bank;return 0;
}
int bladerf_xb200_get_path(struct bladerf *d,bladerf_channel ch,bladerf_xb200_path *p){
    CH;*p=fc<300000000;return 0;
}
int bladerf_set_frequency(struct bladerf *d,bladerf_channel ch,uint64_t v){CH;fc=v;return 0;}
int bladerf_get_frequency(struct bladerf *d,bladerf_channel ch,uint64_t *v){CH;*v=fc;return 0;}
int bladerf_set_sample_rate(struct bladerf *d,bladerf_channel ch,unsigned v,unsigned *a){CH;*a=rate=v;return 0;}
int bladerf_get_sample_rate(struct bladerf *d,bladerf_channel ch,unsigned *v){CH;*v=rate+IS("rate");return 0;}
int bladerf_set_bandwidth(struct bladerf *d,bladerf_channel ch,unsigned b,unsigned *a){CH;*a=b;return 0;}
int bladerf_set_gain_mode(struct bladerf *d,bladerf_channel ch,bladerf_gain_mode g){CH;return 0;}
int bladerf_set_gain(struct bladerf *d,bladerf_channel ch,int v){CH;return 0;}
int bladerf_get_gain(struct bladerf *d,bladerf_channel ch,int *v){CH;*v=30;return 0;}
int bladerf_sync_config(struct bladerf *d,bladerf_channel_layout l,bladerf_format f,
                        unsigned n,unsigned b,unsigned t,unsigned ms){
    assert(l==BLADERF_RX_X1 && f==BLADERF_FORMAT_SC16_Q11_META && !enabled);return 0;
}
int bladerf_enable_module(struct bladerf *d,bladerf_channel ch,bool en){
    CH;enabled=en;ts=0;return 0;
}
int bladerf_sync_rx(struct bladerf *d,void *p,unsigned n,struct bladerf_metadata *m,unsigned ms){
    assert(enabled && attached && m->flags==BLADERF_META_FLAG_RX_NOW);
    count++;
    m->timestamp=ts+(IS("gap")&&count==3);
    m->status=IS("overrun");
    m->actual_count=n-IS("short");
    if(rate==2000000){
        int16_t *z=p;
        double step=6.283185307179586*(145000000.0-fc+(phase?1.2:83.5))/rate;
        for(unsigned i=0;i<n;i++){
            z[2*i]=500*cos(step*(ts+i));z[2*i+1]=500*sin(step*(ts+i));
        }
    }
    ts+=n;seconds+=(double)n/rate*(IS("stall")?2:1);
    return IS("timeout")?-1:0;
}
