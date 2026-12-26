#include "Vnative_top_tb.h"
#include "verilated.h"
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>
using U=uint64_t;
struct Event{U t;int pin,value;};
struct SpiSample{U desired;int ch,value,index;};
int main(int argc,char**argv){
 VerilatedContext context; context.commandArgs(argc,argv);
 Vnative_top_tb d{&context};
 const std::string profile=argc>1?argv[1]:"benchmark";
 const unsigned seed=argc>2?std::stoul(argv[2]):1;
 const bool clockprobe=profile=="clocks";
 const bool bench=profile=="benchmark"||clockprobe,nominal=profile=="nominal",fault=profile=="fault";
 const bool missing=profile=="missing",mode=profile=="mode",campaign=missing||mode;
 std::array<std::vector<int>,3> samples;
 for(int ch=0;ch<3;++ch){std::ifstream f("samples_"+std::to_string(ch)+".txt");int v;while(f>>v)samples[ch].push_back(v);if(samples[ch].size()!=4096){std::cerr<<"Missing samples\n";return 2;}}
 std::vector<Event> events;
 auto add=[&](U t,int pin,int v){events.push_back({t,pin,v});};
 // Pins: reset=0, SCK=1, MOSI=2, CS=3, UART=4, SCL=5, SDA low=6, ACK sample=7.
 add(1000137,0,1);
 if(fault)add(1000000137ULL,8,1);
 const U start=2000000000ULL+131*seed;
 auto spi=[&](U t,int ch,int val){unsigned word=((ch==1?8:0)<<12)|unsigned(val+2048);add(t,3,0);for(int bit=0;bit<16;++bit){U b=t+500000ULL+bit*1000000ULL;add(b,2,(word>>(15-bit))&1);add(b+500000,1,1);add(b+1000000,1,0);}add(t+18000000,3,1);};
 auto uart=[&](U t,int value){unsigned w=unsigned(value)&65535;std::array<int,4> bytes={0xaa,int(w>>8),int(w&255),int((w>>8)^(w&255))};for(int b=0;b<4;++b){U p=t+U(b)*10000000000000ULL/115200;add(p,4,0);for(int k=0;k<8;++k)add(p+U(k+1)*1000000000000ULL/115200,4,(bytes[b]>>k)&1);add(p+9000000000000ULL/115200,4,1);}};
 std::vector<SpiSample> spi_samples;std::ofstream wirelog("wire_schedule.csv");wirelog<<"channel,index,desired_ps,start_ps,value\n";
 if(!bench&&!campaign)for(int ch=0;ch<(fault?1:3);++ch){U interval=fault?20000000ULL:nominal?(ch==0?3906250000ULL:ch==1?2000000000ULL:1000000000ULL):400000000ULL;for(size_t i=0;i<(fault?2048:samples[ch].size());++i){U t=start+i*interval+(ch==1?20000000ULL:ch==2?503:0);if(ch<2)spi_samples.push_back({t,ch,samples[ch][i],int(i)});else{uart(t,samples[ch][i]);wirelog<<ch<<','<<i<<','<<t<<','<<t<<','<<samples[ch][i]<<'\n';}}}
 if(missing){for(int i=0;i<2048;++i)spi_samples.push_back({start+U(i)*20000000,0,samples[0][i],i});for(int i=0;i<64;++i)spi_samples.push_back({60000000000ULL+U(i)*20000000,0,samples[0][2048+i],2048+i});}
 if(mode){
  for(int i=0;i<32;++i)spi_samples.push_back({start+U(i)*20000000,0,samples[0][i],i});
  for(U t:{3000000000ULL,3400000000ULL,3800000000ULL}){add(t,9,0);add(t+100000000,9,1);}
  for(U t:{5000000000ULL,13000000000ULL,21000000000ULL,29000000000ULL}){add(t,9,0);add(t+2000000000ULL,9,1);}
  for(U t:{10000000000ULL,18000000000ULL,26000000000ULL}){spi_samples.push_back({t,0,-1777,-1});spi_samples.push_back({t+20000000,1,1777,-1});uart(t+50000000,12345);}
  for(int i=0;i<2048;++i)spi_samples.push_back({33000000000ULL+U(i)*20000000,0,samples[0][i],i});
 }
 // The two ADC channels share one physical SPI link. Preserve their nominal
 // sample deadlines while serializing the occasional near-coincident words.
 std::stable_sort(spi_samples.begin(),spi_samples.end(),[](auto&a,auto&b){return a.desired<b.desired;});
 U spi_available=0;for(const auto&s:spi_samples){U actual=std::max(s.desired,spi_available);spi(actual,s.ch,s.value);spi_available=actual+20000000;wirelog<<s.ch<<','<<s.index<<','<<s.desired<<','<<actual<<','<<s.value<<'\n';}
 const U stimulus_end=bench?1000000000ULL:missing?65000000000ULL:mode?76000000000ULL:start+(fault?2048ULL*20000000ULL:4096ULL*(nominal?3906250000ULL:400000000ULL));
 auto i2c=[&](U t,int reg,int value){add(t,6,1);t+=5000000;add(t,5,0);for(int byte:{0x90,reg,value}){for(int b=7;b>=0;--b){add(t+1000000,6,((byte>>b)&1)?0:1);add(t+5000000,5,1);add(t+10000000,5,0);t+=10000000;}add(t+1000000,6,0);add(t+5000000,5,1);add(t+7000000,7,0);add(t+10000000,5,0);t+=10000000;}add(t+1000000,6,1);add(t+5000000,5,1);add(t+10000000,6,0);};
 if(!bench&&!fault)for(U t=start+100000000ULL;t<stimulus_end;t+=500000000000ULL){i2c(t,0,98);i2c(t+350000000ULL,1,72);}
 std::stable_sort(events.begin(),events.end(),[](auto&a,auto&b){return a.t<b.t;});
 std::ofstream samplelog("samples.csv"),speclog("spectrogram.csv"),resultlog("results.csv"),ql("queue.csv"),phases("phases.csv"),ddr("ddr_events.csv"),tx("uart_tx.csv"),ack("i2c_ack.csv");
 samplelog<<"ps,channel,index,value,frame,epoch,timestamp\n";speclog<<"ps,channel,index,value,frame,epoch\n";resultlog<<"ps,channel,frame,epoch,timestamp,model_id,class\n";ql<<"ps,channel,index,value,timestamp,epoch,replay_case\n";phases<<"ps,phase,channel,frame\n";ddr<<"ps,event,cmd,address\n";tx<<"ps,byte,stop_ok\n";ack<<"ps,sda\n";
 std::ofstream control("control.csv"),reservations("reservations.csv"),display("display_frames.csv"),phase_extra("phase_observations.csv");
 control<<"ps,epoch,replay_case,trigger,ai_busy,health,decision_valid,source_valid,source_stale,source_error,eeg_flush,ecg_flush,emg_flush,eeg_flushed,ecg_flushed,emg_flushed,wave_count,wave_ptr,wave_drops,eeg_occ,ecg_occ,emg_occ\n";
 reservations<<"ps,channel,frame,epoch,timestamp,ready_mask\n";display<<"ps,epoch,sequence,health,sources,decision_valid\n";phase_extra<<"ps,phase,channel,frame,epoch\n";
 U last_control=UINT64_MAX;unsigned last_ms=UINT32_MAX,old_ready=0;bool old_model=false;
 std::array<unsigned,3> sample_count{},spec_count{},queue_count{};unsigned results=0;U boot_ps=0,fault_ps=0,injection_ps=0;int injection_before=-1,injection_after=-1;bool ready_after_injection=false;
 bool previous_vs=false,capturing=false,captured=false;std::vector<uint8_t> rgb;rgb.reserve(1280*720*3);
 d.serial_clk=0; d.case_next_n=1; d.clk=0;d.ui_clk=0;d.pixel_clk=0;d.rst_n=0;d.corrupt_ddr=0;d.spi_cs_n=1;d.spi_sck=0;d.spi_mosi=0;d.uart_rx_emg=1;d.i2c_scl=1;d.i2c_master_low=0;d.mem_addr=0;d.eval();
 U now=0,sysnext=10000,uinext=5173+seed*13,pixedge=0,pixnext=7013+seed*7;
 U serialedge=0,serialnext=clockprobe?983+seed*11:UINT64_MAX;
 U tx_sample=UINT64_MAX;int tx_bit=-1,tx_byte=0;bool tx_old=true;
 std::array<U,2> clock_count{},clock_last{},clock_sum{},clock_min{UINT64_MAX,UINT64_MAX},clock_max{};std::array<bool,2> clock_old{};
 size_t ei=0;U evals=1,sys_edges=0,ui_edges=0,pixel_edges=0;const U limit=bench?1000000000ULL:stimulus_end+60000000000ULL;
 const auto wall0=std::chrono::steady_clock::now();
 while(now<limit&&!context.gotFinish()){
  U t=std::min({sysnext,uinext,pixnext,serialnext,ei<events.size()?events[ei].t:UINT64_MAX,tx_sample,limit});
  now=t;context.time(t);
  bool sysrise=t==sysnext&&!d.clk,uirise=t==uinext&&!d.ui_clk,pixrise=t==pixnext&&!d.pixel_clk;
  if(sysrise)++sys_edges;if(uirise)++ui_edges;if(pixrise)++pixel_edges;
  // Sample pre-edge stable values: these are exactly the accepted edge payloads.
  if(sysrise&&d.rst_n){
   U signature=(U(d.mode_epoch)<<32)|(U(d.replay_case)<<24)|(U(d.health_state)<<20)|(U(d.decision_valid)<<19)|(U(d.source_valid)<<14)|(U(d.source_stale)<<9)|(U(d.source_error)<<4)|d.replay_trigger;
   if(signature!=last_control||last_ms!=d.now_ms){control<<t<<','<<d.mode_epoch<<','<<unsigned(d.replay_case)<<','<<unsigned(d.replay_trigger)<<','<<unsigned(d.ai_busy)<<','<<unsigned(d.health_state)<<','<<unsigned(d.decision_valid)<<','<<unsigned(d.source_valid)<<','<<unsigned(d.source_stale)<<','<<unsigned(d.source_error)<<','<<d.eeg_flush<<','<<d.ecg_flush<<','<<d.emg_flush<<','<<d.eeg_flushed<<','<<d.ecg_flushed<<','<<d.emg_flushed<<','<<d.wave_eeg_count<<','<<d.wave_eeg_ptr<<','<<d.wave_drops<<','<<d.eeg_occupancy<<','<<d.ecg_occupancy<<','<<d.emg_occupancy<<'\n';last_control=signature;last_ms=d.now_ms;}
   if(d.cache_done)phase_extra<<t<<",cache_done,"<<unsigned(d.channel)<<','<<d.tx_frame<<','<<d.tx_epoch<<'\n';
   if(d.model_ready&&!old_model)phase_extra<<t<<",model_ready,"<<unsigned(d.channel)<<','<<d.tx_frame<<','<<d.tx_epoch<<'\n';old_model=d.model_ready;
   if(d.decision_update)phase_extra<<t<<",decision_update,"<<unsigned(d.result_channel)<<','<<d.result_frame<<','<<d.mode_epoch<<'\n';
   for(int ch=0;ch<3;++ch){if(((d.frame_ready&~old_ready)>>ch)&1)phase_extra<<t<<",frame_ready,"<<ch<<','<<(ch==0?d.eeg_frame:ch==1?d.ecg_frame:d.emg_frame)<<','<<d.mode_epoch<<'\n';if((d.reserve>>ch)&1)reservations<<t<<','<<ch<<','<<(ch==0?d.eeg_frame:ch==1?d.ecg_frame:d.emg_frame)<<','<<(ch==0?d.eeg_epoch:ch==1?d.ecg_epoch:d.emg_epoch)<<','<<(ch==0?d.eeg_stamp:ch==1?d.ecg_stamp:d.emg_stamp)<<','<<unsigned(d.frame_ready)<<'\n';}old_ready=d.frame_ready;
   if(d.boot_run&&!boot_ps){boot_ps=t;phases<<t<<",boot_run,0,0\n";}
   for(int ch=0;ch<3;++ch){if((d.queue_accept>>ch)&1){int v=int16_t(ch==0?d.eeg_input:ch==1?d.ecg_input:d.emg_input);unsigned index=queue_count[ch]++;ql<<t<<','<<ch<<','<<index<<','<<v<<','<<d.now_ms<<','<<d.mode_epoch<<','<<unsigned(d.replay_case)<<'\n';if(index%2048==0)phases<<t<<",acquisition_first,"<<ch<<','<<index/2048<<'\n';if(index%2048==2047)phases<<t<<",acquisition_complete,"<<ch<<','<<index/2048<<'\n';}if((d.reserve>>ch)&1)phases<<t<<",reserve,"<<ch<<','<<sample_count[ch]/2048<<'\n';}
   if(d.sample_fire){unsigned ch=d.channel,index=sample_count[ch]++;samplelog<<t<<','<<ch<<','<<index<<','<<int16_t(d.sample_value)<<','<<d.tx_frame<<','<<d.tx_epoch<<','<<d.tx_timestamp<<'\n';if(index%2048==0)phases<<t<<",sample_first,"<<ch<<','<<d.tx_frame<<'\n';if(index%2048==2047)phases<<t<<",sample_last,"<<ch<<','<<d.tx_frame<<'\n';}
   if(d.spec_valid){unsigned ch=d.channel,index=spec_count[ch]++;speclog<<t<<','<<ch<<','<<index<<','<<unsigned(d.spec_value)<<','<<d.tx_frame<<','<<d.tx_epoch<<'\n';if(index%1024==0)phases<<t<<",spec_first,"<<ch<<','<<d.tx_frame<<'\n';if(index%1024==1023)phases<<t<<",spec_last,"<<ch<<','<<d.tx_frame<<'\n';}
   if(d.result_valid){++results;resultlog<<t<<','<<unsigned(d.result_channel)<<','<<d.result_frame<<','<<d.result_epoch<<','<<d.result_timestamp<<','<<d.result_model<<','<<unsigned(d.result_class)<<'\n';phases<<t<<",result,"<<unsigned(d.result_channel)<<','<<d.result_frame<<'\n';}
  }
  if(uirise&&d.rst_n){if(d.ddr_cmd_fire)ddr<<t<<",cmd,"<<unsigned(d.ddr_cmd)<<','<<d.ddr_addr_obs<<'\n';if(d.ddr_data_fire)ddr<<t<<",write_data,"<<unsigned(d.ddr_cmd)<<','<<d.ddr_addr_obs<<'\n';if(d.ddr_read_valid)ddr<<t<<",read_data,"<<unsigned(d.ddr_cmd)<<','<<d.ddr_addr_obs<<'\n';}
  if(pixrise&&!bench){bool v=d.vs;if((campaign?(results>=1&&t>=stimulus_end&&(!mode||d.mode_epoch==4)):results>=6)&&v&&!previous_vs&&!capturing&&!captured){capturing=true;rgb.clear();}if(capturing&&d.de){rgb.push_back(d.red);rgb.push_back(d.green);rgb.push_back(d.blue);if(rgb.size()==1280*720*3){capturing=false;captured=true;std::ofstream ppm("rtl_frame.ppm",std::ios::binary);ppm<<"P6\n# Actual final-top RGB; RTL simulation, not physical HDMI\n1280 720\n255\n";ppm.write(reinterpret_cast<char*>(rgb.data()),rgb.size());}}previous_vs=v;}
  while(ei<events.size()&&events[ei].t==t){const auto e=events[ei++];switch(e.pin){case 0:d.rst_n=e.value;break;case 1:d.spi_sck=e.value;break;case 2:d.spi_mosi=e.value;break;case 3:d.spi_cs_n=e.value;break;case 4:d.uart_rx_emg=e.value;break;case 5:d.i2c_scl=e.value;break;case 6:d.i2c_master_low=e.value;break;case 7:ack<<t<<','<<unsigned(d.i2c_sda_value)<<'\n';break;case 9:d.case_next_n=e.value;break;case 8:injection_ps=t;injection_before=d.mem_byte;d.corrupt_ddr=e.value;phases<<t<<",ddr_corrupt,0,0\n";break;}}
  if(t==tx_sample){if(tx_bit<8){tx_byte|=unsigned(d.uart_tx)<<tx_bit;++tx_bit;tx_sample+=1000000000000ULL/115200;}else{tx<<t<<','<<tx_byte<<','<<unsigned(d.uart_tx)<<'\n';tx_sample=UINT64_MAX;tx_bit=-1;}}
  if(t==sysnext){d.clk=!d.clk;sysnext+=10000;}
  if(t==uinext){d.ui_clk=!d.ui_clk;uinext+=5000;}
  if(t==pixnext){d.pixel_clk=!d.pixel_clk;++pixedge;pixnext=7013+seed*7+pixedge*2000000ULL/297;}
  if(t==serialnext){d.serial_clk=!d.serial_clk;++serialedge;serialnext=983+seed*11+serialedge*2000000ULL/1485;}
  bool frame_latched=pixrise&&d.frame_latch;
  d.eval();++evals;
  if(clockprobe)for(int k=0;k<2;++k){bool level=k?d.clock_serial:d.clock_pixel;if(level&&!clock_old[k]){if(clock_count[k]){U period=t-clock_last[k];clock_sum[k]+=period;clock_min[k]=std::min(clock_min[k],period);clock_max[k]=std::max(clock_max[k],period);}++clock_count[k];clock_last[k]=t;}clock_old[k]=level;}
  if(frame_latched){display<<t<<','<<d.display_epoch<<','<<d.display_sequence<<','<<unsigned(d.display_health)<<','<<unsigned(d.display_sources)<<','<<unsigned(d.display_decision_valid)<<'\n';phase_extra<<t<<",display_frame_latch,0,0,"<<d.display_epoch<<'\n';}
  if(injection_ps&&t>injection_ps){if(d.model_ready)ready_after_injection=true;if(injection_after<0&&t>injection_ps+10000)injection_after=d.mem_byte;}
  if(tx_sample==UINT64_MAX&&tx_old&&!d.uart_tx){tx_byte=0;tx_bit=0;tx_sample=t+1500000000000ULL/115200;}tx_old=d.uart_tx;
  if(!bench&&captured&&t>=stimulus_end&&(campaign?results>=1:results>=6))break;
  if(d.boot_error||d.ai_error){if(!fault_ps){fault_ps=t;phases<<t<<",fault,0,0\n";}if(!fault)break;}
  if(fault&&fault_ps&&t>=fault_ps+5000000000ULL)break;
 }
 if(clockprobe){std::ofstream co("clock_observations.json");co<<"[";for(int k=0;k<2;++k){if(k)co<<',';co<<"{\"name\":\""<<(k?"serial":"pixel")<<"\",\"rises\":"<<clock_count[k]<<",\"sum_period_ps\":"<<clock_sum[k]<<",\"min_period_ps\":"<<clock_min[k]<<",\"max_period_ps\":"<<clock_max[k]<<"}";}co<<"]\n";}
 std::ofstream memory("ddr_memory.csv");memory<<"channel,index,value\n";for(int ch=0;ch<3;++ch)for(int i=0;i<512;++i){d.mem_addr=ch*4096+i;d.eval();memory<<ch<<','<<i<<','<<unsigned(d.mem_byte)<<'\n';}
 double elapsed=std::chrono::duration<double>(std::chrono::steady_clock::now()-wall0).count();
 std::ofstream summary("native_summary.json");summary<<"{\"profile\":\""<<profile<<"\",\"sim_ps\":"<<now<<",\"wall_seconds\":"<<elapsed<<",\"evals\":"<<evals<<",\"sys_edges\":"<<sys_edges<<",\"ui_edges\":"<<ui_edges<<",\"pixel_edges\":"<<pixel_edges<<",\"boot_ps\":"<<boot_ps<<",\"results\":"<<results<<",\"boot_error\":"<<unsigned(d.boot_error)<<",\"ai_error\":"<<unsigned(d.ai_error)<<",\"spi_errors\":"<<d.spi_errors<<",\"uart_errors\":"<<d.uart_errors<<",\"i2c_errors\":"<<d.i2c_errors<<",\"spo2\":"<<unsigned(d.spo2)<<",\"temp\":"<<unsigned(d.temp)<<",\"spo2_valid\":"<<unsigned(d.spo2_valid)<<",\"temp_valid\":"<<unsigned(d.temp_valid)<<",\"captured_rgb\":"<<(captured?"true":"false")<<",\"counts\":["<<d.eeg_count<<','<<d.ecg_count<<','<<d.emg_count<<"],\"drops\":["<<d.eeg_drop<<','<<d.ecg_drop<<','<<d.emg_drop<<"],\"occupancy\":["<<d.eeg_occupancy<<','<<d.ecg_occupancy<<','<<d.emg_occupancy<<"],\"high_water\":["<<d.eeg_hwm<<','<<d.ecg_hwm<<','<<d.emg_hwm<<"]}\n";
 std::cout<<"sim_ps="<<now<<" wall_seconds="<<elapsed<<" evals="<<evals<<" results="<<results<<"\n";
 std::ofstream fault_summary("fault_observation.json");fault_summary<<"{\"injection_ps\":"<<injection_ps<<",\"injection_before\":"<<injection_before<<",\"injection_after\":"<<injection_after<<",\"fault_ps\":"<<fault_ps<<",\"model_ready\":"<<unsigned(d.model_ready)<<",\"model_integrity_error\":"<<unsigned(d.model_integrity_error)<<",\"ready_after_injection\":"<<(ready_after_injection?"true":"false")<<"}\n";
 d.final();return !fault&&(d.boot_error||d.ai_error)?1:0;
}
