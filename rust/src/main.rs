//! Run the offline harness command line.

use agent_harness::{input, runtime, store};
use clap::{Parser, Subcommand};
use std::{io::Write, path::Path};
#[derive(Parser)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}
#[derive(Subcommand)]
enum Command {
    Run {
        #[arg(long)]
        cases: String,
        #[arg(long)]
        db: String,
        #[arg(long)]
        fixtures: String,
        #[arg(long)]
        output: String,
        #[arg(long, default_value = "fixtures/memory.jsonl")]
        memory: String,
        #[arg(long, default_value = "fixtures/evals.jsonl")]
        evals: String,
    },
    Cancel {
        #[arg(long)]
        db: String,
        #[arg(long)]
        run_id: String,
        #[arg(long)]
        lease_id: String,
    },
    Resume {
        #[arg(long)]
        db: String,
        #[arg(long)]
        run_id: String,
    },
    Resolve {
        #[arg(long)]
        db: String,
        #[arg(long)]
        run_id: String,
        #[arg(long)]
        lease_id: String,
        #[arg(long)]
        step: i64,
        #[arg(long,value_parser=["record-observation","abort"])]
        decision: String,
        #[arg(long)]
        observation: Option<String>,
    },
}
fn main_run(cli: Cli) -> store::HarnessResult<i32> {
    match cli.command {
        Command::Run {
            cases,
            db,
            fixtures,
            output,
            memory,
            evals,
        } => {
            let (cases_v, labels, docs, fixture) =
                input::inputs(&cases, &evals, &memory, &fixtures)?;
            let protected = [&db, &cases, &evals, &memory, &fixtures]
                .iter()
                .map(|x| input::resolved(x))
                .collect::<Result<Vec<_>, _>>()?;
            let out = input::resolved(&output)?;
            let norm = input::resolved(&format!("{output}.normalized.jsonl"))?;
            if out == norm || protected.contains(&out) || protected.contains(&norm) {
                return Err("INVALID_INPUT".into());
            }
            let conn = store::open(Path::new(&db))?;
            std::fs::write(&output, "").map_err(|e| e.to_string())?;
            std::fs::write(format!("{output}.normalized.jsonl"), "").map_err(|e| e.to_string())?;
            let mut failed = false;
            for case in cases_v {
                let label = labels
                    .iter()
                    .find(|x| x["case_id"] == case["case_id"])
                    .unwrap();
                let relevant: Vec<_> = docs
                    .iter()
                    .filter(|x| x["case_id"] == case["case_id"])
                    .cloned()
                    .collect();
                let (id, lease) = store::create(&conn, &case, label, &fixture, &output, &relevant)?;
                println!("{{\"run_id\": \"{}\", \"lease_id\": \"{}\"}}", id, lease);
                std::io::stdout().flush().map_err(|e| e.to_string())?;
                failed |= runtime::execute(&conn, &id, &lease)? == "fail";
            }
            Ok(i32::from(failed))
        }
        Command::Cancel {
            db,
            run_id,
            lease_id,
        } => {
            let c = store::open(Path::new(&db))?;
            store::cancel(&c, &run_id, &lease_id)?;
            Ok(0)
        }
        Command::Resume { db, run_id } => {
            let c = store::open(Path::new(&db))?;
            let lease = store::resume(&c, &run_id)?;
            println!(
                "{{\"run_id\": {}, \"lease_id\": {}}}",
                serde_json::to_string(&run_id).unwrap(),
                serde_json::to_string(&lease).unwrap()
            );
            std::io::stdout().flush().map_err(|e| e.to_string())?;
            if store::run(&c, &run_id)?.status == "needs_resolution" {
                return Err("UNKNOWN_EXTERNAL_EFFECT".into());
            }
            Ok(i32::from(runtime::execute(&c, &run_id, &lease)? == "fail"))
        }
        Command::Resolve {
            db,
            run_id,
            lease_id,
            step,
            decision,
            observation,
        } => {
            let c = store::open(Path::new(&db))?;
            if decision == "record-observation" && observation.is_none() {
                return Err("INVALID_INPUT".into());
            }
            let obs = observation.map(|x| input::read(&x)).transpose()?;
            runtime::resolve(&c, &run_id, &lease_id, step, &decision, obs)?;
            if store::run(&c, &run_id)?.status == "running" {
                Ok(i32::from(
                    runtime::execute(&c, &run_id, &lease_id)? == "fail",
                ))
            } else {
                runtime::write_outputs(&c, &run_id)?;
                Ok(0)
            }
        }
    }
}
fn main() {
    let cli = Cli::parse();
    match main_run(cli) {
        Ok(code) => std::process::exit(code),
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(1)
        }
    }
}
