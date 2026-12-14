/*!
 * UWS Client
 * Copyright (c) 2016 by Mathieu Servillat
 * Licensed under MIT (https://github.com/mservillat/uws-server/blob/master/LICENSE)
 */

// The client fills a Job List table with id=job_list
// <table id="job_list" class="table table-bordered table-striped table-sm"></table>

// It can also show the job parameters located in form inputs with id=id_*

// The properties are listed in a table with id=prop_list
// <table id='prop_list' class="table table-bordered table-striped table-sm"></table>

// The results are shown as bootstrap panels in a div block with id=results_list
// <div id='results_list' class='text-center'></div>

// Some results (stdout, stderr, provxml, provsvg) are shown as bootstrap panels in a div block with id=details_list
// <div id='details_list' class='text-center'></div>

var uws_client = (function($) {
    "use strict";

    // Config
    var DEBUG = true;
    var host_root = location.protocol + '//' + location.host;
    var server_endpoint_jobs = '/uws';
    var server_endpoint_jdl = '/jdl/<jobname>/json';
    var server_endpoint_results = '/store';
    // Base URL of the client, set by initClient() from OPUS_UWS_CLIENT_ENDPOINT
    // (passed to every page in the #client_endpoint element of skeleton.html)
    var client_endpoint = '';
    var client_endpoint_jdl = '/jdl';
    var client_endpoint_jobs = '/jobs';
    var client_endpoint_job_edit = '/job_edit';
    var client_endpoint_job_form = '/job_form';
    var client_endpoint_job_definition = '/job_definition';
    var client_endpoint_proxy = '/proxy';

    var job_list_columns = [
        //'jobName',  // job.jobName
        'jobId',  // job.jobId
        'runId',  // job.runId
        'creationTime',
        'phase',
        'details',
        //'edit',
        //'results',
        'control',
        //'delete',
        //'ownerId',
    ];
    var job_list_column_names = {
        jobName: 'Job Name',
        jobId: 'jobId',
        runId: 'runId',
        ownerId: 'Owner',
        creationTime: 'Creation Time',
        phase: 'Phase',
        edit: 'Open Job',
        details: 'Details',
        results: 'Results',
        control: 'Control',
        delete: 'Delete',
    };
    var job_list_columns_nosort = ['details', 'edit', 'results', 'control', 'delete']

    // Internal
    var jobNames;
    var clients = {};
    var refreshPhaseTimeout = {}; // stores setInterval functions for phase refresh
    var refreshPhaseTimeoutDelay = {}; //
    var timeoutDelays = [2000,2000,3000,4000,5000]; // delays in ms
    var selectedJobId;

    if (!('global' in window)) {
        // console.log('Redefine global');
        var global = {};
    } else {
        //console.log('Use window.global');
        var global = window.global;
    };
    if (!('showMessage' in global)) {
        // console.log('Redefine global functions');
        var fadeOutAll = function () {
            $('.fadeOut').delay(3000).fadeOut(2000);
        };
        global.fadeOutAll = fadeOutAll;
        var showMessage = function (msg, category) {
            if (!category) {
                category = 'info';
            }
            if (category == 'danger' || category == 'error') {
                // error: kept until closed (time to read it)
                $("#messages").append('<div class="alert alert-danger alert-dismissible text-center">' + msg
                    + '<button type="button" class="btn-close" data-bs-dismiss="alert" aria-label="Close"></button></div>');
                return;
            }
            $("#messages").append('<div class="fadeOut alert alert-' + category + ' text-center">' + msg + '</div>');
            fadeOutAll();
        };
        global.showMessage = showMessage;
    }

    //----------
    // LOGGER (show info in console or other logger)

    function logger(lvl_name, msg, exception) {
        if (lvl_name == 'DEBUG' && !DEBUG) { return; };
        if (lvl_name == 'OBJECT') { console.log(msg); return; };
        console.log(lvl_name + ' ' + msg);
        if (exception) { console.log(exception); }
    }


    //----------
    // Scroll to an anchor in the page with slow animation

    function scrollToAnchor(aid){
        // (no anchor in the URL: "#" alone is not a valid selector)
        var elt = $(aid ? document.getElementById(aid) : []);
        if (elt.length != 0) {
            $('html,body').animate( {scrollTop: elt.offset().top}, 'slow' );
        }
    }

    $.event.special.destroyed = {
        remove: function(o) {
                if (o.handler) {
                    o.handler()
            }
        }
    }


    //----------
    // CREATE MANAGER AND CLIENTS

    function initClient(serviceUrl, serverEndpoint, clientEndpoint, jobNames_init, set_job_list_columns=[]){
        jobNames = jobNames_init;
        if (set_job_list_columns.length) {
            job_list_columns = set_job_list_columns;
        };
        if (serverEndpoint.length) {
            server_endpoint_jobs = serverEndpoint;
        };
        if (clientEndpoint.length) {
            client_endpoint = clientEndpoint;
        };
        jobNames.forEach(function(jobName) {
            // Init client
            var url = serviceUrl + server_endpoint_jobs + '/' + jobName;
            clients[jobName] = new uwsLib.uwsClient(url);
            // Get JDL for job
            $.getJSON(serviceUrl + server_endpoint_jdl.replace("<jobname>", jobName), function(jdl) {
                clients[jobName].jdl = jdl;
            }).fail(function() {
                // No job definition: the server is not an OPUS server (e.g. the async endpoint of a TAP server),
                // its jobs are listed and shown with their own parameters and results.
                // With a built-in description for this job list (found from the capabilities of the service, see
                // uws_descriptions.js), jobs can be created and started, else the jobs are not modified (read-only).
                var setDescription = function(description) {
                    if (description) {
                        logger('INFO', 'No job definition for ' + jobName + ': external UWS service, built-in description');
                        clients[jobName].jdl = $.extend(description, {external: true});
                        setReadOnly(READ_ONLY_CREATED);
                    } else {
                        logger('INFO', 'No job definition for ' + jobName + ': external UWS service, read-only');
                        clients[jobName].jdl = {
                            external: true,
                            parameters: {}, parameters_keys: [],
                            used: {}, used_keys: [],
                            generated: {}, generated_keys: [],
                            control_parameters: {}, control_parameters_keys: []
                        };
                        setReadOnly(READ_ONLY_ALL);
                    }
                };
                if (typeof uwsDescriptions !== 'undefined') {
                    uwsDescriptions.find(serviceUrl + server_endpoint_jobs, jobName, function(found) {
                        setDescription(found ? found.description : null);
                    });
                } else {
                    setDescription(null);
                }
            });
            logger('INFO', 'uwsClient at ' + clients[jobName].serviceUrl);
        });
    };

    // Jobs of an external UWS service: buttons disabled
    // - with a built-in description: jobs can be created and started, not aborted, deleted or run again
    // - without description (read-only): nothing is created or modified
    var READ_ONLY_CREATED = '#job_list button.abort, #job_list button.delete, #edit_jdl, #rerun_job';
    var READ_ONLY_ALL = READ_ONLY_CREATED + ', #job_list button.start, #create_new_job';
    var readOnly = '';  // buttons disabled ('' for the jobs of an OPUS server)
    function setReadOnly(buttons) {
        readOnly = buttons || readOnly;
        $(readOnly).attr('disabled', 'disabled').addClass('disabled')
            .attr('title', 'Not available for the jobs of an external UWS service');
    }
    function isReadOnly() {
        return readOnly == READ_ONLY_ALL;
    }
    function isExternal(jobName) {
        return !!(clients[jobName] && clients[jobName].jdl && clients[jobName].jdl.external);
    }

    // Job definition used to show a job: the one of the server, or for an external UWS service, the parameters
    // of the job itself
    function jobJdl(job) {
        var jdl = clients[job.jobName].jdl;
        if (!jdl.external) {
            return jdl;
        }
        // (description of a parameter of the built-in description, if any: the names of the parameters of a job
        // may be in another case, e.g. query for QUERY)
        var described = {};
        for (var dname in jdl.parameters) {
            described[dname.toLowerCase()] = jdl.parameters[dname];
        }
        var parameters = {};
        for (var pname in job.parameters) {
            parameters[pname] = $.extend(
                {datatype: 'xs:string', default: '', annotation: ''}, described[pname.toLowerCase()],
                {required: 'true', options: null}  // all the parameters of the job are shown, as text
            );
        }
        return $.extend({}, jdl, {parameters: parameters, parameters_keys: Object.keys(parameters)});
    }

    function wait_for_jdl(jobName, next_function, args){
        if ((typeof clients[jobName] !== "undefined") && (typeof clients[jobName].jdl !== "undefined")) {
            logger('DEBUG', 'JDL set for ' + jobName);
            logger('OBJECT', clients[jobName].jdl);
            next_function.apply(this, args);
        } else {
            logger('DEBUG', 'Wait for JDL for ' + jobName);
            setTimeout(function(){
                wait_for_jdl(jobName, next_function, args);
            }, 500);
        };
    }


    //----------
    // PREPARE TABLE

    var prepareTable = function(pager = true) {
        $('#job_list').attr('class', 'table table-bordered table-sm mb-0');
        var tcontent = '\
            <thead>\
                <tr>';
        for (var col in job_list_columns) {
            var col_code = job_list_columns[col];
            var col_name = job_list_column_names[col_code];
            var col_class = 'text-center';
            if (job_list_columns_nosort.indexOf(col_code) != -1) {
                col_class += ' sorter-false';
            };
            if (col_code == 'creationTime') {
                col_class += ' sorter-shortDate dateFormat-yyyymmdd';
            };
            tcontent = tcontent + '\
                    <th id="' + col_code + '" class="' + col_class + '">' + col_name + '</th>';
        };
        tcontent = tcontent + '\
                </tr>\
            </thead>\
            <tbody>\
            </tbody>';
        if (pager) {  // line to change pages (not for a single job)
            tcontent = tcontent + '\
            <tfoot>\
                <tr>\
                  <th colspan="' + job_list_columns.length + '" class="ts-pager">\
                   <div class="d-flex flex-wrap align-items-center gap-1">\
                    <div class="btn-group btn-group-sm" role="group">\
                      <button type="button" class="btn btn-outline-secondary first"><span class="bi bi-skip-start-fill"></span></button>\
                      <button type="button" class="btn btn-outline-secondary prev"><span class="bi bi-rewind-fill"></span></button>\
                    </div>\
                    <span class="mx-1">Jobs <span class="pagedisplay"></span></span>\
                    <div class="btn-group btn-group-sm" role="group">\
                      <button type="button" class="btn btn-outline-secondary next"><span class="bi bi-fast-forward-fill"></span></button>\
                      <button type="button" class="btn btn-outline-secondary last"><span class="bi bi-skip-end-fill"></span></button>\
                    </div>\
                    <span class="ms-3">Show</span>\
                    <select class="form-select form-select-sm w-auto pagesize" title="Select page size">\
                      <option selected="selected" value="10">10</option>\
                      <option value="20">20</option>\
                      <option value="30">30</option>\
                      <option value="all">all</option>\
                    </select>\
                    <span>per page</span>\
                    <span class="ms-3">Page</span>\
                    <select class="form-select form-select-sm w-auto pagenum" title="Select page number"></select>\
                    <span class="pagecount"></span>\
                   </div>\
                  </th>\
                </tr>\
            </tfoot>';
        };
        $('#job_list').html(tcontent);
    };


    //----------
    // SELECT JOB

    var selectJob = function(jobId) {
        $('#job_list tbody').find('tr.table-info').removeClass('table-info');
        $('#'+jobId).addClass("table-info");
    }



    //----------
    // DISPLAY functions
    //----------


    //----------
    // DISPLAY PHASE

    var displayPhase = function(jobId, phase) {
        var phase_class = 'btn-outline-secondary';
        var phase_icon = '';
        $('#'+jobId+' td button.results').attr("disabled", "disabled");
        $('#'+jobId+' td button.start').attr("disabled", "disabled");
        $('#'+jobId+' td button.abort').attr("disabled", "disabled");
        switch (phase) {
            case 'PENDING':
                phase_class = 'btn-warning';
                $('#'+jobId+' td button.start').removeAttr("disabled");
                break;
            case 'QUEUED':
                phase_class = 'btn-info';
                $('#'+jobId+' td button.abort').removeAttr("disabled");
                phase_icon = '<span class="bi bi-arrow-clockwise spin"></span>&nbsp;';
                break;
            case 'EXECUTING':
                phase_class = 'btn-primary';
                $('#'+jobId+' td button.abort').removeAttr("disabled");
                phase_icon = '<span class="bi bi-arrow-clockwise spin"></span>&nbsp;';
                break;
            case 'COMPLETED':
                phase_class = 'btn-success';
                $('#'+jobId+' td button.results').removeAttr("disabled");
                break;
            case 'ERROR':
                phase_class = 'btn-danger';
                $('#'+jobId+' td button.results').removeAttr("disabled");
                break;
            case 'ABORTED':
                phase_class = 'btn-danger';
                $('#'+jobId+' td button.results').removeAttr("disabled");
                break;
            case 'UNKNOWN':
                phase_class = 'btn-danger';
                $('#'+jobId+' td button.abort').removeAttr("disabled");
                phase_icon = '<span class="bi bi-arrow-clockwise spin"></span>&nbsp;';
                break;
            case 'HELD':
                phase_class = 'btn-outline-secondary';
                $('#'+jobId+' td button.abort').removeAttr("disabled");
                $('#'+jobId+' td button.start').removeAttr("disabled");
                break;
            case 'ARCHIVED':
                phase_class = 'btn-outline-secondary';
                phase_icon = '<span class="bi bi-archive"></span>&nbsp;';
                break;
            case 'SUSPENDED':
                phase_class = 'btn-outline-secondary';
                $('#'+jobId+' td button.abort').removeAttr("disabled");
                phase_icon = '<span class="bi bi-arrow-clockwise spin"></span>&nbsp;';
                break;
        };
        $('#'+jobId+' td button.phase').html(phase_icon + phase);
        $('#'+jobId+' td button.phase').removeClass( function (index, css) {
            return (css.match(/(^|\s)btn-\S+/g) || []).join(' ');
        });
        $('#'+jobId+' td button.phase').addClass(phase_class + ' btn-sm');
        if (readOnly) {
            setReadOnly();  // buttons enabled above according to the phase
        }
        // Refresh phase if change is expected
        switch (phase) {
            case 'QUEUED':
            case 'EXECUTING':
            case 'UNKNOWN':
            case 'SUSPENDED':
                refreshPhaseTimeout[jobId] = setTimeout(getJobPhase, refreshPhaseTimeoutDelay[jobId], jobId);
        };
    };


    //----------
    // REFRESH PHASE

    var refreshPhase = function(jobId, phase) {
        // Display PHASE button
        displayPhase(jobId, phase);
        // Display properties in table prop_list
        if ($("#prop_list").length) {
            refreshProps(jobId);
        };
        if (phase != 'PENDING') {
            // Set parameter inputs to readonly
            if ($("#job_params").length) {
                $('[id^=id_]').attr('readonly','readonly');
                $('[id^=button_]').attr('disabled','disabled');
            };
        };
        // Display results as panels in div results
        if ($("#results_list").length) {
            refreshResults(jobId);
        };
        if (phase == 'COMPLETED') {
            logger('INFO', 'Job completed '+jobId);
        };
    };


    //----------
    // DISPLAY JOB ROW

    // top: row added at the top of the table (new job), else at the bottom (order of the job list of the server:
    // newest first for an OPUS server)
    var displayJobRow = function(job, top=false){
        logger('OBJECT', job);
        var creation_time = job.creationTime;  //.split("T");
        if (creation_time.length == 1) {
            creation_time = "";
        //} else {
        //    creation_time = creation_time[0]+' '+creation_time[1].split('+')[0];
        };
        var times = '';
        var param_list = '';
//        var start_time = job.startTime.split("T");
//        if (start_time.length == 1) {
//            start_time = "";
//        } else {
//            start_time = start_time[0]+' '+start_time[1].split('+')[0];
//        };
//        var end_time = job.endTime.split("T");
//        if (end_time.length == 1) {
//            end_time = "";
//        } else {
//            end_time = end_time[0]+' '+end_time[1].split('+')[0];
//        };
//        var destr_time = job.destruction.split("T");
//        if (destr_time.length == 1) {
//            destr_time = "";
//        } else {
//            destr_time = destr_time[0]+' '+destr_time[1].split('+')[0];
//        };
//        var times = 'creation:    \t'+creation_time+'\n'+'start:         \t'+start_time+'\n'+'end:           \t'+end_time+'\n'+'destruction:\t'+destr_time
//        var param_list = "jobid = " + job.jobId + '\nParameters:';
//        for (var pname in job.parameters) {
//            var pvalue = job.parameters[pname].value;
//            pvalue = decodeURIComponent(pvalue).replace(/[+]/g, " ");
//            param_list += '\n' + pname + ' = ' + pvalue;
//        };

        var row = '<tr id='+ job.jobId +' jobname='+ job.jobName +'>';
        var col_content = {
            jobName: '<td class="text-center" style="vertical-align: middle;" title="' + param_list + '">' + job.jobName + '</td>',
            jobId: '<td class="text-center" style="vertical-align: middle;">' + job.jobId + '</td>',
            runId: '<td class="text-center" style="vertical-align: middle;">' + job.runId + '</td>',
            ownerId: '<td class="text-center" style="vertical-align: middle;">' + job.ownerId + '</td>',
            creationTime: '<td class="text-center" style="vertical-align: middle;" title="' + times + '">' + creation_time + '</td>',
            phase: '\
                <td class="text-center" style="vertical-align: middle;">\
                    <button type="button" class="phase btn btn-outline-secondary btn-sm">PHASE...</button>\
                </td>',
            edit: '\
                <td class="text-center" style="vertical-align: middle;">\
                    <button type="button" class="properties btn btn-outline-secondary btn-sm" title="Open Job">\
                        <span class="bi bi-info-circle-fill"></span>\
                        <span class="d-none d-lg-inline">&nbsp;Open Job</span>\
                    </button>\
                </td>',
            details: '\
                <td class="text-center" style="vertical-align: middle;">\
                    <div class="btn-group">\
                        <button type="button" class="properties btn btn-outline-secondary btn-sm" title="Properties">\
                            <span class="bi bi-info-circle-fill"></span>\
                            <span class="d-none">&nbsp;Properties</span>\
                        </button>\
                        <button type="button" class="parameters btn btn-outline-secondary btn-sm" title="Parameters">\
                            <span class="bi bi-pencil-square"></span>\
                            <span class="d-none">&nbsp;&nbsp;Parameters</span>\
                        </button>\
                        <button type="button" class="results btn btn-outline-secondary btn-sm" title="Results">\
                            <span class="bi bi-download"></span>\
                            <span class="d-none">&nbsp;Results</span>\
                        </button>\
                    </div>\
                </td>',
            results: '\
                <td class="text-center" style="vertical-align: middle;">\
                    <button type="button" class="results btn btn-outline-secondary btn-sm" title="Results">\
                        <span class="bi bi-download"></span>\
                        <span class="d-none d-lg-inline">&nbsp;Results</span>\
                    </button>\
                </td>',
            control: '\
                <td class="text-center" style="vertical-align: middle;">\
                    <div class="btn-group">\
                        <button type="button" class="start btn btn-outline-secondary btn-sm" title="Start">\
                            <span class="bi bi-play-fill"></span>\
                            <span class="d-none">&nbsp;Start</span>\
                        </button>\
                        <button type="button" class="log btn btn-outline-secondary btn-sm" title="Get current log">\
                            <span class="bi bi-question-circle-fill"></span>\
                            <span class="d-none">&nbsp;Start</span>\
                        </button>\
                        <button type="button" class="abort btn btn-outline-secondary btn-sm" title="Abort">\
                            <span class="bi bi-power"></span>\
                            <span class="d-none">&nbsp;Abort</span>\
                        </button>\
                        <button type="button" class="delete btn btn-outline-secondary btn-sm" title="Delete">\
                            <span class="bi bi-trash"></span>\
                            <span class="d-none">&nbsp;Delete</span>\
                        </button>\
                    </div>\
                </td>',
            delete: '\
                <td class="text-center" style="vertical-align: middle;">\
                    <button type="button" class="delete btn btn-outline-secondary btn-sm" title="Delete">\
                        <span class="bi bi-trash"></span>\
                        <span class="d-none d-lg-inline">&nbsp;Delete</span>\
                    </button>\
                </td>',
        };
        for (var col in job_list_columns) {
            var col_code = job_list_columns[col];
            row = row + col_content[col_code];
        };
        var col_code = 'ownerId';
        var col_name = job_list_column_names[col_code];
        if ($.inArray(col_code, job_list_columns) == -1) {
            if (job.ownerId.length > 0) {
                var headers = [];
                // Add Owner column header
                $('#job_list > thead > tr > th').each(function(){
                    headers.push($(this).text());
                });
                if ($.inArray(col_name, headers) == -1) {
                    logger('INFO', 'Adding Owner column');
                    // Add column 'Owner', add 'ownerId' to job_list_columns
                    job_list_columns.push(col_code);
                    $('#job_list > thead > tr').append('<<th id="' + col_code +'" class="text-center">' + col_name +
                    '</th>');
                    // Extend tfoot colspan
                    $('#job_list > tfoot > tr > th').attr('colspan', 7);
                };
                row = row + col_content[col_code];
            };
        };
        row = row + '</tr>';
//        var row = '\
//            <tr id='+ job.jobId +' jobname='+ job.jobName +'>\
//                <td class="text-center" style="vertical-align: middle;" title="' + param_list + '">' + job.jobName + '</td>\
//                <td class="text-center" style="vertical-align: middle;">' + job.runId + '</td>\
//                <td class="text-center" style="vertical-align: middle;" title="' + times + '">' + creation_time + '</td>\
//                <td class="text-center" style="vertical-align: middle;">\
//                    <button type="button" class="phase btn btn-outline-secondary">PHASE...</button>\
//                </td>\
//                <td class="text-center" style="vertical-align: middle;">\
//                    <div class="btn-group">\
//                        <button type="button" class="properties btn btn-outline-secondary btn-sm">\
//                            <span class="bi bi-info-circle-fill"></span>\
//                            <span class="d-none d-lg-inline">&nbsp;Properties</span>\
//                        </button>\
//                        <button type="button" class="parameters btn btn-outline-secondary btn-sm">\
//                            <span class="bi bi-pencil-square"></span>\
//                            <span class="d-none d-lg-inline">&nbsp;&nbsp;Parameters</span>\
//                        </button>\
//                        <button type="button" class="results btn btn-outline-secondary btn-sm">\
//                            <span class="bi bi-download"></span>\
//                            <span class="d-none d-lg-inline">&nbsp;Results</span>\
//                        </button>\
//                    </div>\
//                </td>\
//                <td class="text-center" style="vertical-align: middle;">\
//                    <div class="btn-group">\
//                        <button type="button" class="start btn btn-outline-secondary btn-sm">\
//                            <span class="bi bi-play-fill"></span>\
//                            <span class="d-none d-lg-inline">&nbsp;Start</span>\
//                        </button>\
//                        <button type="button" class="abort btn btn-outline-secondary btn-sm">\
//                            <span class="bi bi-power"></span>\
//                            <span class="d-none d-lg-inline">&nbsp;Abort</span>\
//                        </button>\
//                        <button type="button" class="delete btn btn-outline-secondary btn-sm">\
//                            <span class="bi bi-trash"></span>\
//                            <span class="d-none d-lg-inline">&nbsp;Delete</span>\
//                        </button>\
//                    </div>\
//                </td>\
//            </tr>';
        // Insert row in table
        if (top) {
            $('#job_list tbody').prepend(row);
        } else {
            $('#job_list tbody').append(row);
        };
        // Display phase according to phase status, and update on click
        displayPhase(job.jobId, job.phase);
        // Refresh phase button
        $('#'+job.jobId+' td button.phase').click( function() {
            var jobId = $(this).parents("tr").attr('id');
            getJobPhase(jobId);
        });
        // Start job button
        $('#'+job.jobId+' td button.start').click( function() {
            var jobId = $(this).parents("tr").attr('id');
            startJob(jobId);
        });
        // Get log button
        $('#'+job.jobId+' td button.log').click( function() {
            var jobId = $(this).parents("tr").attr('id');
            var jobName = $(this).parents("tr").attr('jobname');
            var logURL = clients[jobName].serviceUrl + "/" + jobId + "/stdout"
            window.open(logURL, "_blank", "width=800, height=400");
        });
        // Abort job button
        $('#'+job.jobId+' td button.abort').click( function() {
            var jobId = $(this).parents("tr").attr('id');
            var isOk = window.confirm("Abort job\nAre you sure?");
            if (isOk) {
                abortJob(jobId);
            };
        });
        // Delete job button
        $('#'+job.jobId+' td button.delete').click( function() {
            var jobId = $(this).parents("tr").attr('id');
            var isOk = window.confirm("Delete job\nAre you sure?");
            if (isOk) {
                destroyJob(jobId);
            };
        });
    };


    //----------
    // DISPLAY JOB

    var displayJob = function(job, top=false){
        // Display row
        displayJobRow(job, top);
        // Events for Details buttons
        $('#'+job.jobId+' td button.properties').click( function() {
            var jobId = $(this).parents("tr").attr('id');
            var jobName = $(this).parents("tr").attr('jobname');
            selectJob(jobId);
            window.location.href = client_endpoint + client_endpoint_job_edit + "/" + jobName + "/" + jobId + '#properties';
        });
        $('#'+job.jobId+' td button.parameters').click( function() {
            var jobId = $(this).parents("tr").attr('id');
            var jobName = $(this).parents("tr").attr('jobname');
            selectJob(jobId);
            window.location.href = client_endpoint + client_endpoint_job_edit + "/" + jobName + "/" + jobId + '#parameters';
        });
         $('#'+job.jobId+' td button.results').click( function() {
            var jobId = $(this).parents("tr").attr('id');
            var jobName = $(this).parents("tr").attr('jobname');
            selectJob(jobId);
            window.location.href = client_endpoint + client_endpoint_job_edit + "/" + jobName + "/" + jobId + '#results';
        });
    };


    //----------
    // DISPLAY PROPS

    var displayProps = function(job){
        for (var p in job) {
            if (job[p]) {
                switch (p) {
                    case 'parameters':
                    case 'results':
//                        var res_str = '<tr><td><strong>'+p+'</strong></td><td>';
//                        for (var res in job[p]) {
//                            res_str += res+': '+decodeURIComponent(job[p][res])+'<br/>';
//                        };
//                        $('#prop_list').append(res_str+'</td></tr>');
                        break;
                    default:
                        $('#prop_list').append('<tr><td><strong>'+p+'</strong></td><td>'+job[p]+'</td></tr>');
                };
            };
        };
    };


    //----------
    // DISPLAY PARAMS (as forms)

    var displayParamFormInput = function(pname, p, container = '#job_params'){
        var phide = ''
        var pclass = 'row mb-3'
        if (p.required == 'false') { //.toLowerCase()
            phide = ' style="display:none; color:grey"';
            pclass = 'row mb-3 optional';
        };
        // default value and description may not be given in the job definition (null)
        var pdefault = (p.default == null) ? '' : p.default;
        var pannotation = (p.annotation == null) ? '' : p.annotation;
        var row = '\
            <div class="' + pclass + '"' + phide + '>\
                <label class="col-md-2 col-form-label">' + pname + '</label>\
                <div id="div_' + pname + '" class="col-md-6 controls">\
                    <input class="form-control" id="id_' + pname + '" name="' + pname + '" type="text" value="' + pdefault + '"/>\
                </div>\
                <div class="col-md-4 form-text">\
                    ' + pannotation + '\
                </div>\
            </div>';
        row = row.trim();  // no text around the row: a group without rows is empty (see .params-group)
        if (p.control == 'true') {
            if ($('#params_control').length) {
                $('#params_control').append(row);
            } else if ($('#add_control').length) {
                $('#add_control').before(row);
            } else {
                $('#job_params').append(row);
            };
            $('#id_'+pname).wrap('<div class="input-group"></div>');
            // Add remove button
            $('#id_'+pname).parent().append('\
                <span class="input-group-btn">\
                    <button id="button_'+pname+'" class="btn btn-outline-secondary" type="button" title="Remove item">\
                        <span class="bi bi-x-lg"></span>\
                    </button>\
                </span>');
            // Add event
            $('#button_'+pname).click( function() {
                $('#div_'+pname).parent().remove();
            });
        } else {
            $(container).append(row);
        };
    };
    // An input of the job (used entity) is a file, given by upload, URL or identifier, when its definition has a
    // url (file://$ID, or a URL template with $ID); without url, it is a value given as is to the job
    var isFileInput = function(p){
        return p.datatype == 'file' || !!p.url;
    };
    // Input of several files: a file input with a multiplicity of * or more than 1 (see the server)
    var isMultipleInput = function(p){
        var m = String(p.multiplicity || '').trim();
        return isFileInput(p) && (m == '*' || (/^\d+$/.test(m) && parseInt(m) > 1));
    };
    // File input: upload a file ('file'), or give a URL or an identifier ('text')
    var setFileInputMode = function(pname, mode){
        $('#id_'+pname).attr('type', mode);
        if (mode == 'text') {
            // text (not url): a URL, or an identifier (in the entity store, or used with the URL template)
            var several = $('#id_'+pname).prop('multiple');
            $('#id_'+pname).attr('placeholder', several
                ? 'URLs, or identifiers of the entities (separated by spaces or commas)'
                : 'URL, or identifier of the entity');
        };
        $('#div_'+pname+' .url-template').toggle(mode == 'text');
    };
    var displayParamFormInputType = function(pname, p){
        if (p.widget == 'textarea') {
            // long text (e.g. query of a TAP job)
            var input = $('#id_'+pname);
            var textarea = $('<textarea class="form-control" rows="6" style="font-family: monospace;"></textarea>')
                .attr({id: 'id_'+pname, name: pname}).val(input.val());
            input.replaceWith(textarea);
            return;
        };
        if (isFileInput(p)) {
            $('#id_'+pname).attr('type', 'file');
            if (isMultipleInput(p)) {
                // several files can be selected (the attribute is ignored in URL/ID mode)
                $('#id_'+pname).prop('multiple', true);
            };
            $('#id_'+pname).wrap('<div class="input-group"></div>');
            $('#id_'+pname).parent().append('\
                <span class="input-group-btn">\
                    <button id="button_'+pname+'" class="btn btn-outline-secondary" type="button" title="Give a file, or a URL, or an identifier">\
                        File <span class="bi bi-arrow-left-right"></span> URL/ID\
                    </button>\
                </span>');
            // URL template of the job definition (url with $ID): an identifier that is not in the entity store is
            // replaced in it by the server, shown under the field in URL/ID mode
            if (/^https?:\/\//.test(p.url)) {
                $('<small class="form-text url-template" style="display:none"></small>')
                    .append('URL used with identifiers: ', $('<code></code>').text(p.url))
                    .appendTo('#div_'+pname);
            };
            $('#button_'+pname).click( function() {
                setFileInputMode(pname, $('#id_'+pname).attr('type') == 'file' ? 'text' : 'file');
            });
        };
        if ((p.datatype.indexOf('long') > -1)
            || (p.datatype.indexOf('int') > -1)
            || (p.datatype.indexOf('float') > -1)
            || (p.datatype.indexOf('double') > -1)) {
            $('#id_'+pname).attr('type', 'number');
            $('#id_'+pname).attr('step', 'any');
            if (p.min) {
                $('#id_'+pname).attr('min', p.min);
            };
            if (p.max) {
                $('#id_'+pname).attr('max', p.max);
            };
        };
        if (p.datatype.indexOf('anyURI') > -1) {
            $('#id_'+pname).attr('type', 'url');
        };
        if (p.datatype.indexOf('bool') > -1) {
            // Change to checkbox
            // in a box of the size of an input (aligned with the buttons of an input group)
            $('#id_'+pname).removeClass('form-control').addClass('form-check-input mt-0');
            $('#id_'+pname).attr('type', 'checkbox');
            $('#id_'+pname).wrap('<div class="checkbox form-control d-flex align-items-center"></div>');
            var val = p.default //.toLowerCase();
            if ((val == 'true') || (val == 'yes')) {
                $('#id_'+pname).attr('checked', 'checked');
            };
        };
        if (p.options) {
            // change input to select and run selectpicker
            logger('DEBUG', 'Change text input to select input with limited options');
            var elt = '\
                <select class="selectpicker" id="id_' + pname + '" name="' + pname + '">\n\
                </select>\n';

            $('#id_'+pname).replaceWith(elt);
            var options = p.options.split(',');
            for (var i in options) {
                $('#id_'+pname).append('<option>' + options[i] + '</option>');
            };
            // (list created once all the options are added, to keep their order)
            $('select[name=' + pname + ']').val(p.default);
            $('select[name=' + pname + ']').attr('data-width', '100%').selectpicker();
            $('.selectpicker').selectpicker('refresh');
        };
    };
    var displayParamFormOk = function(jobName, init_params){
        $('#loading').hide();
        // Run displayParamForm before to check that jdl is defined
        var jdl = clients[jobName].jdl;
        // Description of the jobs of an external service (e.g. TAP query, with the limits of the server)
        if (jdl.external && jdl.annotation) {
            $('#job_params').append('<p class="text-muted">' + jdl.annotation + '</p>');
        };
        // Groups of fields: control parameters, inputs, parameters (a line under a group that is not empty)
        $('#job_params').append('<div id="params_control" class="params-group"></div>'
            + '<div id="params_used" class="params-group"></div>'
            + '<div id="params_parameters" class="params-group"></div>');
        // First field is the runId
        if (jdl.control_parameters_keys.indexOf('runId') > -1) {
            displayParamFormInput('runId', {'default': jobName, 'annotation': 'User specific identifier for the job', 'control': 'true'});
        };
        // Create form fields from JDL
        for (var pkey in jdl.used_keys) {
            var pname = jdl.used_keys[pkey];
            // Add form input if pname is not a parameter already
            if ($.inArray(pname, Object.keys(jdl.parameters)) == -1) {
                var p = jdl.used[pname];
                displayParamFormInput(pname, p, '#params_used')
                displayParamFormInputType(pname, p)
            };
        };
        for (var pkey in jdl.parameters_keys) {
            var pname = jdl.parameters_keys[pkey];
            if ($('#id_' + pname).length == 0) {
                var p = jdl.parameters[pname];
                displayParamFormInput(pname, p, '#params_parameters')
                displayParamFormInputType(pname, p)
            };
        };
        // Fill with init_params
        for(var pname in init_params){
            if (init_params.hasOwnProperty(pname)){
                var pvalue = init_params[pname];
                // work with key and value
                pvalue = decodeURIComponent(pvalue).replace(/[+]/g, " ");
                // Add control parameter (it does not exist previously)
                if ($('#id_' + pname).length == 0) {
                    var pdesc = jdl.control_parameters[pname];
                    displayParamFormInput(pname, {'default': '', 'annotation': pdesc, 'control': 'true'})
                };
                // Update form fields
                $('#id_' + pname).attr('value', pvalue);
                // If type=file, and a value is given (URL, or identifier of the entity store), then switch type to text
                if ($('#id_'+pname).attr('type') == 'file' && pvalue) {
                    setFileInputMode(pname, 'text');
                };
            };
        };
        // Add buttons
        var elt = '\
            <div id="add_control" class="row mb-3">\n\
                <label class="col-md-2 col-form-label">Add control parameters</label>\n\
                <div class="col-md-6 controls">\n\
                    <select id="control_parameters" name="control_parameters" class="selectpicker" title="Chose parameter" data-width="100%">\n\
                        <option data-hidden="true"></option>\n\
                    </select>\n\
                </div>\n\
            </div>\n\
            <div id="form-buttons" class="row mb-3">\n\
                <div class="offset-md-2 col-md-10">\n\
                    <button type="submit" class="btn btn-primary">Submit</button>\n\
                    <button type="reset" class="btn btn-outline-secondary">Reset</button>\n\
                    <button id="showopt" type="button" class="btn btn-outline-secondary">Show optional parameters</button>\n\
                </div>\n\
            </div>\n';
        $('#job_params').append(elt);
        // (no control parameter to add, e.g. external UWS service: the list is not shown)
        if (jdl.control_parameters_keys.length == 0) {
            $('#add_control').hide();
        };
        // Add options to control parameters dropdown
        for (var pkey in jdl.control_parameters_keys) {
            var pname = jdl.control_parameters_keys[pkey];
            $('#control_parameters').append('<option value="' + pname + '">' + pname + '</option>');
        };
        $('.selectpicker').selectpicker('refresh');
        // Event to add control parameter
        $('#control_parameters').on('change', function(){
            var pname = $('#control_parameters').val();
            if (!pname) {
                return;
            }
            $('#control_parameters').selectpicker('val', '');  // the same parameter can be chosen again
            if ($('#id_' + pname).length == 0) {
                var pdesc = jdl.control_parameters[pname];
                displayParamFormInput(pname, {'default': '', 'annotation': pdesc, 'control': 'true'})
            } else {
                $('#id_' + pname).focus();
            };
        });
        // Event to show optional parameters
        $('#showopt').click( function() {
            var btext = $('#showopt').html();
            if (btext.indexOf('Show') > -1) {
                $('.optional').show();
                $('#showopt').html("Hide optional parameters");
            } else {
                $('.optional').hide();
                $('#showopt').html("Show optional parameters");
            };
        });
    };
    var displayParamFormOkFilled = function(job){
        $('#loading').hide();
        var jdl = jobJdl(job);
        // Create form fields from JDL
        // list all used entities
        for (var pkey in jdl.used_keys) {
            var pname = jdl.used_keys[pkey];
            if ($.inArray(pname, Object.keys(jdl.parameters)) == -1) {
                var p = jdl.used[pname];
                displayParamFormInput(pname, p);
                if (!isFileInput(p)) {
                    $('#id_'+pname).wrap('<div class="input-group"></div>');
                    // Add Update buttons (possible to update params when pĥase is PENDING in UWS 1.0 - but not yet implemented)
                    $('#id_'+pname).parent().append('<span class="input-group-btn"><button id="button_'+pname+'" class="btn btn-outline-secondary" type="button">Update</button></span>');
                    // Change input type
                    displayParamFormInputType(pname, p);
                } else {
                    // param is a file, but only a text is shown
                    $('#id_'+pname).attr('disabled','disabled');
                    if (!(pname in job.parameters)) {
                        $('#id_'+pname).wrap('<div class="input-group"></div>');
                        $('#id_'+pname).parent().append('<span class="input-group-text" style="line-height: 1.4;"><small>default used</small></span>');
                    };
                };
                // Change right corners for checkbox and select inside input-group
                if (p.datatype.indexOf('bool') > -1) {
                    $('#id_'+pname).parent().attr('style','border-bottom-right-radius: 0px; border-top-right-radius: 0px;');
                };
                if (p.options) {
                    $('button[data-id=id_'+pname+']').attr('style','border-bottom-right-radius: 0px; border-top-right-radius: 0px; opacity: 1;');
                };
            }
        };
        // list remaining parameters from JDL
        for (var pkey in jdl.parameters_keys) {
            var pname = jdl.parameters_keys[pkey];
            var p = jdl.parameters[pname];
            displayParamFormInput(pname, p);
            if (p.datatype != 'file') {
                $('#id_'+pname).wrap('<div class="input-group"></div>');
                // Add Update buttons (possible to update params when pĥase is PENDING in UWS 1.0 - but not yet implemented)
                $('#id_'+pname).parent().append('<span class="input-group-btn"><button id="button_'+pname+'" class="btn btn-outline-secondary" type="button">Update</button></span>');
                // Change input type
                displayParamFormInputType(pname, p);
            } else {
                // param is a file, but only a text is shown
                $('#id_'+pname).attr('disabled','disabled');
                if (!(pname in job.parameters)) {
                    $('#id_'+pname).wrap('<div class="input-group"></div>');
                    $('#id_'+pname).parent().append('<span class="input-group-text" style="line-height: 1.4;"><small>default used</small></span>');
                };
            };
            // Change right corners for checkbox and select inside input-group
            if (p.datatype.indexOf('bool') > -1) {
                $('#id_'+pname).parent().attr('style','border-bottom-right-radius: 0px; border-top-right-radius: 0px;');
            };
            if (p.options) {
                $('button[data-id=id_'+pname+']').attr('style','border-bottom-right-radius: 0px; border-top-right-radius: 0px; opacity: 1;');
            };
        };
        // Add control parameters if they are set
        for (var pkey in jdl.control_parameters_keys) {
            var pname = jdl.control_parameters_keys[pkey];
            if (pname in job.parameters) {
                if ($('#id_' + pname).length == 0) {
                    var pdesc = jdl.control_parameters[pname];
                    displayParamFormInput(pname, {'default': '', 'annotation': pdesc})
                };
                $('#id_'+pname).attr('disabled','disabled');
            };
        };
        // Disable Update button if job is not PENDING
        // (the parameters of a job of an external UWS service are not modified)
        if (job.phase != 'PENDING' || jdl.external) {
            //$('#id_'+pname).removeAttr('readonly');
            //$('#id_'+pname).removeAttr('disabled');
            //$('#button_'+pname).removeAttr('disabled');
            $('#job_params input').attr('disabled','disabled');
            $('#job_params select').attr('disabled','disabled');
            $('#job_params textarea').attr('disabled','disabled');
            $('#job_params button').attr('disabled','disabled');
        };
        // Fill value from job
        $('#job_params').append('<input id="all_params" name="all_params" type="hidden" value=""/>');
        var qs = {};
        for (var pname in job.parameters) {
            var pvalue = job.parameters[pname].value;
            if (!jdl.external) {
                // (values of an external service are shown as they are, e.g. a query with % or +)
                pvalue = decodeURIComponent(pvalue).replace(/[+]/g, " ");
            };
            if (pname != 'control_parameters') {
                qs[pname] = pvalue;
            };
            // Add in param_list table (if present in DOM)
            $('#param_list').append('<tr><td><strong>' + pname + '</strong></td><td>' + pvalue + '</td></tr>');
            // Update form fields
            $('#id_' + pname).attr('value', pvalue);
            $('textarea#id_' + pname).val(pvalue);
        };
        $('.selectpicker').selectpicker('refresh');
        $('#all_params').attr('value', JSON.stringify(qs));
        // Add buttons
        var elt = '\
            <div id="form-buttons" class="row mb-3">\n\
                <div class="offset-md-2 col-md-6">\n\
                    <button id="showopt" type="button" class="btn btn-outline-secondary">Show optional parameters</button>\n\
                </div>\n\
            </div>\n';
        $('#job_params').append(elt);
        $('#showopt').click( function() {
            var btext = $('#showopt').html();
            if (btext.indexOf('Show') > -1) {
                $('.optional').show();
                $('#showopt').html("Hide optional parameters");
            } else {
                $('.optional').hide();
                $('#showopt').html("Show optional parameters");
            };
        });

    };
    var displayParamForm = function(jobName, init_params){
        $('#loading').show();
        wait_for_jdl(jobName, displayParamFormOk, [jobName, init_params]);
    };
    var displayParams = function(job){
        $('#loading').show();
        wait_for_jdl(job.jobName, displayParamFormOkFilled, [job]);
    };


    //----------
    // DISPLAY RESULTS

    // Preview of a text result, with colors for JSON and XML (HTML of a pre element)
    var escapeHtml = function(txt){
        return txt.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
    };
    var highlightJson = function(txt){
        try {
            txt = JSON.stringify(JSON.parse(txt), undefined, 2);
        } catch (e) {
            return escapeHtml(txt);  // not valid JSON: text as it is
        }
        return escapeHtml(txt).replace(
            /("(\\u[a-fA-F0-9]{4}|\\[^u]|[^\\"])*")(\s*:)?|\b(true|false|null)\b|-?\d+(\.\d+)?([eE][+-]?\d+)?/g,
            function (match, string, _char, colon, literal) {
                if (string) {
                    return colon ? '<span class="hl-key">' + string + '</span>' + colon
                        : '<span class="hl-string">' + string + '</span>';
                }
                return '<span class="' + (literal ? 'hl-literal' : 'hl-number') + '">' + match + '</span>';
            });
    };
    // XML text indented: one element per line, nested by depth, a short element with simple children (e.g. a row of
    // a table) on one line, a long tag with one attribute per line. The text is returned as it is if it is not
    // well-formed XML, or too long.
    var XML_PRETTY_MAX = 3000000;  // characters
    var XML_LINE_MAX = 110;
    var prettyXml = function(txt){
        if (txt.length > XML_PRETTY_MAX) {
            return txt;
        }
        var doc;
        try {
            doc = new DOMParser().parseFromString(txt, 'application/xml');
        } catch (e) {
            return txt;
        }
        if (doc.getElementsByTagName('parsererror').length) {
            return txt;
        }
        var INDENT = '  ';
        var esc = function(text) {
            return text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
        };
        var attributes = function(element) {
            return Array.from(element.attributes).map(function(a) {
                return a.name + '="' + esc(a.value).replace(/"/g, '&quot;') + '"';
            });
        };
        // child nodes, without the texts made of spaces only
        var children = function(element) {
            return Array.from(element.childNodes).filter(function(n) {
                return !(n.nodeType == 3 && !n.nodeValue.trim());
            });
        };
        var isText = function(n) { return n.nodeType == 3 || n.nodeType == 4; };
        var text = function(n) {
            return (n.nodeType == 4) ? '<![CDATA[' + n.nodeValue + ']]>' : esc(n.nodeValue.trim());
        };
        // element with text only (or empty)
        var isLeaf = function(element) { return children(element).every(isText); };
        var leaf = function(element, open) {
            var kids = children(element);
            return kids.length ? open + '>' + kids.map(text).join('') + '</' + element.nodeName + '>' : open + '/>';
        };
        var openTag = function(element, indent) {
            var attrs = attributes(element);
            var tag = '<' + element.nodeName + (attrs.length ? ' ' + attrs.join(' ') : '');
            if (indent.length + tag.length > XML_LINE_MAX && attrs.length > 1) {
                tag = '<' + element.nodeName + '\n'
                    + attrs.map(function(a) { return indent + INDENT + INDENT + a; }).join('\n');
            }
            return tag;
        };
        var compactTag = function(element) {
            var attrs = attributes(element);
            return '<' + element.nodeName + (attrs.length ? ' ' + attrs.join(' ') : '');
        };
        var lines = [];
        var write = function(node, indent) {
            switch (node.nodeType) {
                case 1:
                    if (isLeaf(node)) {
                        lines.push(indent + leaf(node, openTag(node, indent)));
                        return;
                    }
                    var kids = children(node);
                    if (kids.every(function(k) { return k.nodeType == 1 && isLeaf(k); })) {
                        var line = indent + compactTag(node) + '>'
                            + kids.map(function(k) { return leaf(k, compactTag(k)); }).join('')
                            + '</' + node.nodeName + '>';
                        if (line.length <= XML_LINE_MAX) {
                            lines.push(line);
                            return;
                        }
                    }
                    lines.push(indent + openTag(node, indent) + '>');
                    kids.forEach(function(k) { write(k, indent + INDENT); });
                    lines.push(indent + '</' + node.nodeName + '>');
                    return;
                case 3:
                case 4:
                    lines.push(indent + text(node));
                    return;
                case 7:
                    lines.push(indent + '<?' + node.target + ' ' + node.data + '?>');
                    return;
                case 8:
                    lines.push(indent + '<!--' + node.nodeValue + '-->');
                    return;
                case 10:
                    lines.push(indent + new XMLSerializer().serializeToString(node));
                    return;
            }
        };
        var declaration = txt.match(/^\s*(<\?xml[^>]*\?>)/);
        if (declaration) {
            lines.push(declaration[1]);
        }
        Array.from(doc.childNodes).forEach(function(node) { write(node, ''); });
        return lines.join('\n');
    };
    var highlightXml = function(txt){
        return escapeHtml(txt).replace(
            /(&lt;!--[\s\S]*?--&gt;)|(&lt;\?[\s\S]*?\?&gt;)|(&lt;\/?)([\w:.-]+)([\s\S]*?)(\/?&gt;)/g,
            function (match, comment, pi, open, name, attrs, close) {
                if (comment) {
                    return '<span class="hl-comment">' + comment + '</span>';
                }
                if (pi) {
                    return '<span class="hl-comment">' + pi + '</span>';
                }
                attrs = attrs.replace(/([\w:.-]+)(\s*=\s*)("[^"]*"|'[^']*')/g,
                    '<span class="hl-attr">$1</span>$2<span class="hl-string">$3</span>');
                return '<span class="hl-tag">' + open + name + '</span>' + attrs + '<span class="hl-tag">' + close + '</span>';
            });
    };
    var previewText = function(txt, type){
        if (type == 'application/json') {
            return highlightJson(txt);
        }
        if (type == 'text/xml') {
            return highlightXml(prettyXml(txt));
        }
        return escapeHtml(txt);
    };

    // Result of a job of an external UWS service, when the service gives no type or name for it: type from the
    // format parameter of the job (see results in uws_descriptions.js), file named after the job
    var externalResult = function(jdl, job, r) {
        var info = {type: job.results[r].mimetype, name: job.results[r].filename};
        var rules = jdl.results;
        if (!rules) {
            return info;
        }
        if (!info.type) {
            // value of the format parameter of the job (names of parameters in any case)
            var value = '';
            (rules.format_parameters || []).forEach(function(pname) {
                for (var jname in job.parameters) {
                    if (!value && jname.toLowerCase() == pname.toLowerCase()) {
                        value = (job.parameters[jname].value || '').trim();
                    }
                }
            });
            if (!value) {
                info.type = rules.default_mimetype;
            } else {
                var format = (jdl.output_formats || []).filter(function(f) {
                    return f.names.map(function(n) { return n.toLowerCase(); }).indexOf(value.toLowerCase()) != -1;
                })[0];
                info.type = format ? format.mime : (value.indexOf('/') != -1 ? value : undefined);
            }
        }
        if (!info.name && info.type) {
            var extension = (rules.extensions || {})[info.type.split(';')[0].trim()];
            info.name = job.jobName + '_' + job.jobId + (r == 'result' ? '' : '_' + r) + (extension ? '.' + extension : '');
        }
        return info;
    };
    // Message of an error of the server for a result (e.g. 404: file deleted as the job is archived)
    var resultError = function(r, xhr){
        var msg = (xhr.responseText || '').match(/<pre>[\s\S]*<\/pre>/g);
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g, '');
        } else {
            msg = (xhr.status == 404) ? 'file not found on the server' : 'error ' + xhr.status + ' ' + xhr.statusText;
        }
        logger('WARNING', 'result ' + r, msg);
        global.showMessage('Result ' + r + ': ' + msg, 'warning');
    };
    // Preview of a result not loaded: its box is removed, the button is back to "Show preview"
    var previewFailed = function(r_id){
        $('#' + r_id + ' div.card-body').remove();
        $('#' + r_id).removeClass('preview_loaded');
        var button = $('#' + r_id + ' div.card-header div.btn-group a.preview');
        button.html(button.html().replace('Hide', 'Show').replace('close', 'open'));
    };
    // Run available() if the file of a result can be downloaded, else show the error of the server
    // (HEAD request: the file is not transferred, then GET to read the error message)
    var withResult = function(r, url, available){
        $('#loading').show();
        $.ajax({
            url : url,
            type : 'HEAD',
            success : function() {
                $('#loading').hide();
                available();
            },
            error : function() {
                $.ajax({
                    url : url,
                    dataType : 'text',
                    complete : function(xhr) {
                        $('#loading').hide();
                        resultError(r, xhr);
                    }
                });
            }
        });
    };
    // r_download: name of the downloaded file, for a result of an external UWS service (the file is then not checked
    // before its download: not all the services answer to HEAD requests)
    // Copy a text to the clipboard, then call done(true|false)
    // (navigator.clipboard needs HTTPS or localhost, else a hidden textarea is used)
    var copyText = function(text, done){
        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(text).then(function() { done(true); }, function() { done(false); });
            return;
        };
        var area = $('<textarea style="position: fixed; opacity: 0;"></textarea>').val(text).appendTo('body');
        area[0].select();
        var ok = false;
        try { ok = document.execCommand('copy'); } catch (e) { ok = false; };
        area.remove();
        done(ok);
    };
    var displayResult = function(list, r, r_fname, r_type, r_url, r_url_auth, r_download){
        var rsplit = r.replace(/\./g, '_')
        var r_id = 'result_'+rsplit
        var r_url_base = r_url.split('?ID=')[0];
        var r_name = r_url.split('/').pop();
        var r_eid = r_name.split('?ID=').pop();
        var r_fname_display = "";
        if (r_fname && r_fname.length != 0) {
            r_fname_display = ": " + r_fname;
        }
        // type not always given (e.g. results of an external UWS service)
        var r_type_display = r_type ? ' [' + r_type + ']' : '';
        var r_panel = '\
            <div id="'+r_id+'" class="card mb-3" value="'+r_url+'">\
                <div class="card-header clearfix">\
                    <span class="float-start" style="padding-top: 4px;">\
                        <span class="card-title"><strong>'+r+'</strong>'+r_fname_display+'</span>'+r_type_display+'\
                    </span>\
                    <div class="btn-group float-end">\
                    </div>\
                </div>\
            </div>';
        // Add to list
        $('#'+list).append(r_panel);
        // Some results are shown in the details box if present
        // $('#'+r_id+' div.card-header span a').html('Download ['+r_type+']');
        // Add download button through proxy (with auth)
        $('#'+r_id+' div.card-header div.btn-group').append('\
            <a class="preview btn btn-outline-secondary btn-sm">\
                <span class="bi bi-eye"></span>\
                Show preview\
            </a>\
            <a class="download btn btn-outline-secondary btn-sm" href="' + r_url_auth + '">\
                <span class="bi bi-download"></span>\
                Download\
            </a>'
        );
        // Copy the identifier of the result in the entity store (e.g. to give it as input of another job)
        // (only for a result in the store: URL ending with ?ID=<entity_id>)
        if (list == 'results_list' && r_url.indexOf('?ID=') > -1) {
            var copy_btn = $('<a class="copy-id btn btn-outline-secondary btn-sm"></a>')
                .attr('title', 'Copy the identifier of the result: ' + r_eid)
                .html('<span class="bi bi-clipboard"></span> Copy ID');
            $('#'+r_id+' div.card-header div.btn-group').prepend(copy_btn);
            copy_btn.click(function() {
                copyText(r_eid, function(ok) {
                    var icon = copy_btn.find('span.bi');
                    icon.attr('class', ok ? 'bi bi-check-lg' : 'bi bi-x-lg');
                    copy_btn.attr('title', ok ? 'Copied: ' + r_eid : 'Cannot copy, identifier: ' + r_eid);
                    setTimeout(function() { icon.attr('class', 'bi bi-clipboard'); }, 1500);
                });
            });
        };
        // Download: check that the file is available first (e.g. deleted if the job is archived)
        // (not for a file on another server, e.g. result of an external UWS service: plain link)
        var r_local = (new URL(r_url_auth, window.location.href).origin == window.location.origin);
        $('#'+r_id+' div.card-header div.btn-group a.download').click(function(event) {
            if (!r_local) {
                return;
            }
            if (r_download) {
                $(this).attr('download', r_download);
                return;
            }
            event.preventDefault();
            withResult(r, r_url_auth, function() {
                window.location.href = r_url_auth;
            });
        });
//            <a class="adownload btn btn-outline-secondary btn-sm" href="' + r_url + '">\
//                <span class="bi bi-download"></span>\
//                Anonymous Download\
//            </a>'
        // Show preview according to result type (file extension)
        // (XML types as text/xml, e.g. VOTable, other text types as text/plain)
        var r_preview = r_type;
        if (/xml/.test(r_type || '') && r_type != 'image/svg+xml') {
            r_preview = 'text/xml';
        } else if (/^text\/(csv|tab-separated-values|plain)/.test(r_type || '')) {
            r_preview = 'text/plain';
        } else if (/json/.test(r_type || '')) {
            r_preview = 'application/json';
        }
        switch (r_preview) {
            // FITS files can be SAMPed
            case 'image/fits':
                // Show image preview
                $('#'+r_id+' div.card-header div.btn-group a.preview').hide();
                //$('#'+r_id+' div.card-body').html('\
                //    <img class="img-thumbnail" src="/static/images/crab_cta.png" />\
                //');
                // Add SAMP button
                $('#'+r_id+' div.card-header div.btn-group').append('\
                    <button type="button" class="samp btn btn-outline-secondary btn-sm"><span class="bi bi-send-fill"></span> SAMP</button>'
                );
                // Add event on SAMP button click
                $('#'+r_id+' div.card-header div.btn-group button.samp').click(function() {
                    // var url = $(this).parents(".panel").attr('value');
                    //var name = url.split('/').pop();
                    var url_result = r_url_base + "/" + r_eid + "/" + r + ".fits";
                    console.log(url_result);
                    samp_client.samp_fits(url_result, r + ".fits");
                });
                break;
            // Show images
            case 'image/jpeg':
            case 'image/png':
            case 'image/gif':
                // Show image preview
                $('#'+r_id+' div.card-header div.btn-group a.preview').click(function() {
                    var txt = $(this).html();
                    if (!($('#'+r_id).hasClass('preview_loaded'))) {
                        $('#'+r_id).append('\
                            <div class="card-body">\
                                <img class="img-thumbnail" src="' + r_url_auth + '" />\
                            </div>\
                        ');
                        $('#'+r_id).addClass('preview_loaded');
                        console.log('Preview loaded for ' + r_id);
                        // image not loaded (e.g. file deleted as the job is archived): error of the server shown
                        $('#'+r_id+' div.card-body img').on('error', function() {
                            previewFailed(r_id);
                            withResult(r, r_url_auth, function() {});
                        });
                    };
                    if (txt.indexOf('Show') !== -1) {
                        $('#'+r_id+' div.card-body').show();
                        $(this).html(txt.replace('Show', 'Hide').replace('open', 'close'));
                    } else {
                        $('#'+r_id+' div.card-body').hide();
                        $(this).html(txt.replace('Hide', 'Show').replace('close', 'open'));
                    };
                });
                break;
            // Show text (with colors for JSON and XML)
            case 'text/plain':
            case 'text/xml':
            case 'application/json':
                // show the text in a pre element
                $('#'+r_id+' div.card-header div.btn-group a.preview').click(function() {
                    var txt = $(this).html();
                    if (!($('#'+r_id).hasClass('preview_loaded'))) {
                        $('#'+r_id).append('<div class="card-body"><pre class="text-preview"></pre></div>');
                        $('#loading').show();
                        $.ajax({
                            url : r_url_auth,
                            dataType: "text",
                            context: r_id,  // Set this=r_id for success function
                            success: function (txt) {
                                $('#loading').hide();
                                $('#' + this + ' div.card-body pre.text-preview').html(previewText(txt, r_preview));
                                $('#'+r_id).addClass('preview_loaded');
                                console.log('Preview loaded for ' + this);
                            },
                            error: function(xhr, status, exception) {
                                $('#loading').hide();
                                console.log(exception);
                                previewFailed(this);
                                resultError(r, xhr);
                            }
                        });
                    };
                    if (txt.indexOf('Show') !== -1) {
                        $('#'+r_id+' div.card-body').show();
                        $(this).html(txt.replace('Show', 'Hide').replace('open', 'close'));
                    } else {
                        $('#'+r_id+' div.card-body').hide();
                        $(this).html(txt.replace('Hide', 'Show').replace('close', 'open'));
                    };
                });
                break;
            // Show SVG
            case 'image/svg+xml':
                $('#'+r_id+' div.card-header div.btn-group a.preview').click(function() {
                    var txt = $(this).html();
                    if (!($('#'+r_id).hasClass('preview_loaded'))) {
                        $('#'+r_id).append('\
                            <div class="card-body">\
                            </div>\
                        ');
                        var r_id_svg = r_id
                        $('#'+r_id+' div.card-body').load(r_url_auth, function(response, status, xhr) {
                            if (status == 'error') {
                                previewFailed(r_id_svg);
                                resultError(r, xhr);
                                return;
                            }
                            $('#' + r_id_svg + ' > div.card-body > svg').attr('width', '100%');
                        });
                        $('#'+r_id).addClass('preview_loaded');
                        console.log('Preview loaded for ' + r_id);
                    };
                    if (txt.indexOf('Show') !== -1) {
                        $('#'+r_id+' div.card-body').show();
                        $(this).html(txt.replace('Show', 'Hide').replace('open', 'close'));
                    } else {
                        $('#'+r_id+' div.card-body').hide();
                        $(this).html(txt.replace('Hide', 'Show').replace('close', 'open'));
                    };
                });
                break;
            // Unknown content_type
            default:
                $('#'+r_id+' div.card-header div.btn-group a.preview').hide();
        };
    };
    var displayResultsOk = function(job){
        $('#loading').hide();
        var jdl = clients[job.jobName].jdl;
        var serviceUrl = clients[job.jobName].serviceUrl;
        var details_keys =['jdl', 'stdout','stderr','provjson','provxml','provsvg'];
        var final_phase = ['COMPLETED', 'ABORTED', 'ERROR', 'ARCHIVED']  // logs and provenance are kept when a job is archived
        $('#results_list').html('');
        //var generated_keys = jdl.generated_keys.concat(['stdout','stderr','provjson','provxml','provsvg']);
        for (var rkey in jdl.generated_keys) {
            var r = jdl.generated_keys[rkey];
            // if r is in job.results
            if ($.inArray(r, Object.keys(job.results)) !== -1) {
                var r_url = job.results[r].href;
                var r_type = job.results[r].mimetype;
                var r_fname = job.results[r].filename;
                var r_url_auth = r_url.split('?').pop();
                if (r_url_auth != r_url) {
                    r_url_auth = client_endpoint + client_endpoint_proxy + server_endpoint_results + '?' + r_url_auth
                };
                // var r_type = jdl.generated[r]['content_type']; //r_name.split('.').pop();
                displayResult('results_list', r, r_fname, r_type, r_url, r_url_auth);
            };
        };
        for (var r in job.results) {
            if (jdl.generated_keys.includes(r) == false) {
                if (details_keys.includes(r) == false) {
                    logger('INFO', 'additional result found: ' + r);
                    var r_url = job.results[r].href;
                    var r_type = job.results[r].mimetype;
                    var r_fname = job.results[r].name;
                    var r_url_auth = r_url.split('?').pop();
                    if (r_url_auth != r_url) {
                        r_url_auth = client_endpoint + client_endpoint_proxy + server_endpoint_results + '?' + r_url_auth
                    };
                    if (jdl.external) {
                        // result of an external UWS service: type and name found from the job, file downloaded
                        // through the proxy if it is on the server of the service (file name, preview)
                        var r_info = externalResult(jdl, job, r);
                        var server_direct = $('#server_url_direct').attr('value');
                        r_url_auth = r_url;
                        if (server_direct && r_url.indexOf(server_direct + '/') == 0) {
                            r_url_auth = client_endpoint + client_endpoint_proxy + r_url.substring(server_direct.length);
                        };
                        displayResult('results_list', r, r_info.name, r_info.type, r_url, r_url_auth, r_info.name);
                        continue;
                    };
                    displayResult('results_list', r, r_fname, r_type, r_url, r_url_auth);
                };
            };
        };
        $('#details_list').html('');
        for (var rkey in details_keys) {
            var r = details_keys[rkey];
            if ($.inArray(r, Object.keys(job.results)) !== -1) {
                var r_url = serviceUrl + '/' + job.jobId + '/' + r;
                var r_url_auth = client_endpoint + client_endpoint_proxy + server_endpoint_jobs + '/' + job.jobName + '/' + job.jobId + '/' + r;
                var r_type = 'text/plain';
                switch (r) {
                    case 'provjson':
                        r_type = 'application/json'
                        break;
                    case 'provxml':
                        r_type = 'text/xml'
                        break;
                    case 'provsvg':
                        r_type = 'image/svg+xml'
                        break;
                };
                if (final_phase.includes(job.phase)) {
                    displayResult('details_list', r, r, r_type, r_url, r_url_auth);
                };
            };
        };
    };
    var displayResults = function(job){
        $('#loading').show();
        wait_for_jdl(job.jobName, displayResultsOk, [job]);
    };


    //----------
    // DISPLAY SINGLE JOB INFO

    var displaySingleJobOk = function(jobName, jobId){
        $('#loading').show();
        prepareTable(false);
        clients[jobName].getJobInfos(jobId, displaySingleJobSuccess, displaySingleJobError);
    };
    var displaySingleJob = function(jobName, jobId){
        $('#loading').show();
        wait_for_jdl(jobName, displaySingleJobOk, [jobName, jobId]);
    };
    var displaySingleJobSuccess = function(job){
        $('#loading').hide();
        displayJobRow(job);
        // Display properties in table prop_list
        displayProps(job);
        // Display parameters in id_* fields
        displayParamFormOkFilled(job);
        // Display results as panels in div results
        displayResultsOk(job);
        // Show div_job
        $("#div_job").show();
        // Slide to
        var hash = window.location.hash.substring(1);
        if (hash != 'results') {
            if ($("#"+hash+"_btn").hasClass("collapsed")) {
                $("#"+hash+"_panel").collapse("show");
                $("#"+hash+"_btn").removeClass("collapsed");
            };
        };
        if (hash != 'properties') {
            scrollToAnchor(hash);
        };
        // Back to job list on remove
        // $("#"+job.jobId).on("remove", function () {
        $("#"+job.jobId).on('destroyed', function() {
            $("#div_job").hide();
            setTimeout(function(){
                window.location.href = client_endpoint + client_endpoint_jobs + "/" + job.jobName;  // + "?msg=deleted&jobid=" + jobId;
            }, 3000);
        });
        // Change click event for Details buttons
        $('#'+job.jobId+' td button.properties').click( function() {
            if ($("#properties_btn").hasClass("collapsed")) {
                $("#properties_panel").collapse("show");
                $("#properties_btn").removeClass("collapsed");
            };
            scrollToAnchor('properties');
        });
        $('#'+job.jobId+' td button.parameters').click( function() {
            if ($("#parameters_btn").hasClass("collapsed")) {
                $("#parameters_panel").collapse("show");
                $("#parameters_btn").removeClass("collapsed");
            };
            scrollToAnchor('parameters');
        });
        $('#'+job.jobId+' td button.results').click( function() {
            if ($("#results_btn").hasClass("collapsed")) {
                $("#results_panel").collapse("show");
                $("#results_btn").removeClass("collapsed");
            };
            scrollToAnchor('results');
        });
    };
    var displaySingleJobError = function(jobId, xhr, status, exception){
        $('#loading').hide();
        $("#div_job").hide();
        var msg = '<strong>Job does not exist</strong>: ' + jobId + ', going back to job list'
        global.showMessage(msg, 'warning');
        logger('WARNING', 'displaySingleJob '+ jobId, exception);
        setTimeout(function(){
            window.location.href = client_endpoint + client_endpoint_jobs;  // + "?msg=missing&jobid=" + jobId;
        }, 3000);
    };


    //----------
    // REFRESH PROPS

    var refreshProps = function(jobId){
        $('#loading').show();
        var jobName = $('#'+jobId).attr('jobname');
        clients[jobName].getJobInfos(jobId, refreshPropsSuccess, refreshPropsError);
    };
    var refreshPropsSuccess = function(job){
        $('#loading').hide();
        $("#prop_list").html('');
        displayProps(job);
        logger('DEBUG', 'Properties refreshed');
    };
    var refreshPropsError = function(jobId, xhr, status, exception){
        $('#loading').hide();
        logger('ERROR', 'refreshProps '+ jobId, exception);
        var msg = 'Cannot refresh properties of job ' + jobId;
        global.showMessage(msg, 'danger');
    };


    //----------
    // REFRESH RESULTS

    var refreshResults = function(jobId){
        $('#loading').show();
        var jobName = $('#'+jobId).attr('jobname');
        clients[jobName].getJobInfos(jobId, refreshResultsSuccess, refreshResultsError);
    };
    var refreshResultsSuccess = function(job){
        $('#loading').hide();
        displayResults(job);
        logger('DEBUG', 'Results refreshed');
    };
    var refreshResultsError = function(jobId, xhr, status, exception){
        $('#loading').hide();
        logger('ERROR', 'refreshResults '+ jobId, exception);
        var msg = 'Cannot refresh results of job ' + jobId;
        global.showMessage(msg, 'danger');
    };



    //----------
    // GET functions
    //----------


    //----------
    // GET JOB LIST

    // The ARCHIVED jobs are not listed by default (UWS 1.1): all the phases are asked to list them too
    var ALL_PHASES = ['PENDING', 'QUEUED', 'EXECUTING', 'COMPLETED', 'ERROR', 'ABORTED', 'UNKNOWN', 'HELD',
                      'SUSPENDED', 'ARCHIVED'];
    var showArchived = false;
    var setShowArchived = function(show) {
        showArchived = !!show;
    };

    var getJobList = function() {
        prepareTable();
        for (var i in jobNames) {
            $('#loading').show();
            var jobName = jobNames[i];
            logger('INFO', 'Get job list for ' + jobName);
            clients[jobName].getJobList(getJobListSuccess, getJobListError, showArchived ? ALL_PHASES : null);
            // clients[jobName].getJobListInfos(getJobListSuccess, getJobListError);
        };
    };
    var getJobListSuccess = function(jobs) {
        $('#loading').hide();
        if (jobs.length == 0){
            //$('#job_list').html(' ');
            logger('INFO', 'Job list is empty');
        } else {
            logger('INFO', 'Displaying job list, containing ' + jobs.length + ' jobs...');
            for (var i = 0; i < jobs.length; i++) {
                var job = jobs[i];
                if (!$('#'+job.jobId).length) {
                    displayJob(job);
                };
            };
        };
        // Sort and pages of the table (opus_table.js)
        opusTable.init(document.getElementById('job_list'));
        logger('INFO', 'Job list loaded ');
        $('#div_table').show();
    };
    // Details of the jobs of the list, for a job list that only gives the identifier and the phase of the jobs (e.g.
    // external UWS service): one request per job (a few at a time) to fill its run id, owner and creation time and
    // update its phase, then the list is sorted by creation time, newest first.
    // progress(done, total, finished) is called after each job.
    var DETAILS_REQUESTS = 4;  // requests at the same time
    var getJobListDetails = function(progress) {
        progress = progress || function() {};
        var rows = $('#job_list tbody tr').toArray();
        var total = rows.length, done = 0, next = 0, running = 0;
        var cell = function(row, column) {
            var index = job_list_columns.indexOf(column);
            return (index == -1) ? $() : $(row).children('td').eq(index);
        };
        var finish = function() {
            var index = job_list_columns.indexOf('creationTime');
            var table = document.getElementById('job_list');
            if (index != -1 && table && table.opusTable) {
                table.opusTable.sortBy(index, false);
            }
            logger('INFO', 'Details loaded for ' + total + ' jobs');
            progress(done, total, true);
        };
        var step = function() {
            running--;
            done++;
            if (done == total) {
                finish();
            } else {
                progress(done, total, false);
                run();
            }
        };
        var run = function() {
            while (running < DETAILS_REQUESTS && next < total) {
                (function(row) {
                    running++;
                    clients[$(row).attr('jobname')].getJobInfos(row.id, function(job) {
                        cell(row, 'runId').text(job.runId);
                        cell(row, 'ownerId').text(job.ownerId);
                        cell(row, 'creationTime').text(job.creationTime);
                        if ($('#' + row.id).length) {
                            displayPhase(row.id, job.phase);
                        }
                        step();
                    }, step);
                })(rows[next++]);
            }
        };
        if (total == 0) {
            progress(0, 0, true);
            return;
        }
        progress(0, total, false);
        run();
    };
    var getJobListError = function(xhr, status, exception) {
        $('#loading').hide();
        //var responseJSON = $.parseJSON( xhr.responseText );
        //var dataHtml = $($.parseHTML(xhr.responseText)).children('html');
        //$('pre', $(dataHtml)).each( function() {
        //    // 'this' refers to the pre element
        //    $(this).html();
        //});
        var msg = xhr.responseText.match(/<pre>[\s\S]*<\/pre>/g)
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g,'');
        }
        logger('ERROR', 'getJobList', msg);
        global.showMessage(msg, 'danger');
    };


    //----------
    // GET JOB PHASE

    var getJobPhase = function(jobId) {
        var jobName = $('#'+jobId).attr('jobname');
        clients[jobName].getJobPhase(jobId, getJobPhaseSuccess, getJobPhaseError);
    };
    var getJobPhaseSuccess = function(jobId, phase) {
        var phase_init = $('#'+jobId+' td button.phase').html().split(";").pop();
        clearTimeout(refreshPhaseTimeout[jobId]);
        logger('INFO', 'Phase is '+phase+' (was '+phase_init+') for job '+jobId);
        //logger('DEBUG',phase_init+' --> '+phase);
        if (phase != phase_init) {
            refreshPhaseTimeoutDelay[jobId] = timeoutDelays[0]
            refreshPhase(jobId, phase);
        }
        else{
            // Refresh phase if change is expected
            switch (phase) {
                case 'QUEUED':
                case 'EXECUTING':
                case 'UNKNOWN':
                case 'SUSPENDED':
                    var timeoutDelaysId = timeoutDelays.indexOf(refreshPhaseTimeoutDelay[jobId])
                    if (timeoutDelaysId < timeoutDelays.length - 1) {
                        refreshPhaseTimeoutDelay[jobId] = timeoutDelays[timeoutDelaysId + 1]
                    }
                    refreshPhaseTimeout[jobId] = setTimeout(getJobPhase, refreshPhaseTimeoutDelay[jobId], jobId);
            }
        };
        //add timeout if phase is QUEUED, EXECUTING,
        //refreshPhaseTimeout[jobId] = setTimeout(getJobPhase, refreshPhaseTimeoutDelay[jobId], jobId);

    };
    var getJobPhaseError = function(jobId, xhr, status, exception){
        logger('ERROR', 'getJobPhase '+ jobId, exception);
        var msg = xhr.responseText.match(/<pre>[\s\S]*<\/pre>/g)
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g,'');
        }
        var msg = 'Cannot get phase of job ' + jobId + ': ' + msg;
        global.showMessage(msg, 'danger');
    };


    //----------
    // GET JOB INFO

    var getJobInfos = function(jobId){
        $('#loading').show();
        var jobName = $('#'+jobId).attr('jobname');
        clients[jobName].getJobInfos(jobId,getJobInfosSuccess, getJobInfosError);
    };
    var getJobInfosSuccess = function(job){
        $('#loading').hide();
        alert(JSON.stringify(job, null, 4));
    };
    var getJobInfosError = function(jobId, xhr, status, exception){
        $('#loading').hide();
        logger('ERROR', 'getJobInfos '+ jobId, exception);
        var msg = xhr.responseText.match(/<pre>[\s\S]*<\/pre>/g)
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g,'');
        }
        var msg = 'Cannot get info of job ' + jobId + ': ' + msg;
        global.showMessage(msg, 'danger');
    };


    //----------

    // GET JOB RESULTS
    var getJobResults = function(jobId){
        $('#loading').show();
        var jobName = $('#'+jobId).attr('jobname');
        clients[jobName].getJobResults(jobId, getJobResultsSuccess, getJobResultsError);
    };
    var getJobResultsSuccess = function(jobId, results){
        $('#loading').hide();
        alert('Results for job '+ jobId + ' :\n' + JSON.stringify(results, null, 4));
    };
    var getJobResultsError = function(jobId, xhr, status, exception){
        $('#loading').hide();
        logger('ERROR', 'getJobResults '+ jobId, exception);
        var msg = xhr.responseText.match(/<pre>[\s\S]*<\/pre>/g)
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g,'');
        }
        var msg = 'Cannot get job results for job' + jobId + ': ' + msg;
        global.showMessage(msg, 'danger');
    };



    //----------
    // POST functions
    //----------


    //----------
    // CREATE JOB

    var createJob = function(jobName, jobParams) {
        $('#loading').show();
        var csrf_token = $('#csrf_token').attr('value');
        clients[jobName].createJob(jobParams, createJobSuccess, createJobError, csrf_token);
    };
    var createJobSuccess = function(job) {
        $('#loading').hide();
        logger('INFO', 'Job created with id='+job.jobId+' jobname='+job.jobName);
        var job_page = client_endpoint + client_endpoint_job_edit + "/" + job.jobName + "/" + job.jobId;
        if (isExternal(job.jobName) && job.phase == 'PENDING') {
            // external UWS service that does not start the job at its creation (PHASE=RUN ignored, e.g. some TAP
            // servers): the job is started, then shown (even if it cannot be started)
            var show_job = function() { window.location.href = job_page; };
            $('#loading').show();
            clients[job.jobName].startJob(job.jobId, show_job, show_job, $('#csrf_token').attr('value'));
            return;
        }
        // redirect to URL + job_id
        window.location.href = job_page;
    };
    var createJobError = function(xhr, status, exception){
        $('#loading').hide();
        logger('ERROR', 'createJob', exception);
        var msg = xhr.responseText.match(/<pre>[\s\S]*<\/pre>/g)
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g,'');
        }
        var msg = 'Cannot create job: ' + msg;
        global.showMessage(msg, 'danger');
    };


    //----------
    // CREATE TEST JOB

    var createTestJob = function(jobName, jobParams) {
        var csrf_token = $('#csrf_token').attr('value');
        clients[jobName].createJob(jobParams, createTestJobSuccess, createJobError, csrf_token);
    };
    var createTestJobSuccess = function(job) {
        $('#loading').hide();
        logger('INFO', 'Test job created with id='+job.jobId+' jobname='+job.jobName);
        displayJob(job, true);  // new job: at the top of the list
    };


    //----------
    // START JOB

    var startJob = function(jobId, csrf_token='') {
        $('#loading').show();
        var jobName = $('#'+jobId).attr('jobname');
        var csrf_token = $('#csrf_token').attr('value');
        clients[jobName].startJob(jobId, startJobSuccess, startJobError, csrf_token);
    };
    var startJobSuccess = function(jobId) {
        $('#loading').hide();
        logger('INFO', 'Job started '+jobId);
        getJobPhase(jobId);
    };
    var startJobError = function(jobId, xhr, status, exception){
        $('#loading').hide();
        logger('ERROR', 'startJob '+jobId, exception);
        var msg = xhr.responseText.match(/<pre>[\s\S]*<\/pre>/g)
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g,'');
        }
        var msg = 'Cannot start job ' + jobId + ': ' + msg;
        global.showMessage(msg, 'danger');
    };


    //----------
    // ABORT JOB

    var abortJob = function (jobId){
        $('#loading').show();
        var jobName = $('#'+jobId).attr('jobname');
        var csrf_token = $('#csrf_token').attr('value');
        clients[jobName].abortJob(jobId, abortJobSuccess, abortJobError, csrf_token);
    };
    var abortJobSuccess = function(jobId){
        $('#loading').hide();
        clearTimeout(refreshPhaseTimeout[jobId]);
        logger('INFO', 'Job aborted '+jobId);
        getJobPhase(jobId);
    };
    var abortJobError = function(jobId, xhr, status, exception){
        $('#loading').hide();
        logger('ERROR', 'abortJob '+ jobId, exception);
        var msg = xhr.responseText.match(/<pre>[\s\S]*<\/pre>/g)
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g,'');
        }
        var msg = 'Cannot abort job ' + jobId + ': ' + msg;
        global.showMessage(msg, 'danger');
    };


    //----------
    // DESTROY JOB

    var destroyJob = function (jobId){
        $('#loading').show();
        var jobName = $('#'+jobId).attr('jobname');
        var csrf_token = $('#csrf_token').attr('value');
        clients[jobName].destroyJob(jobId, destroyJobSuccess, destroyJobError, csrf_token);
    };
    var destroyJobSuccess = function(jobId, jobs){
        $('#loading').hide();
        try {
            var msg = '<strong>Job deleted</strong>: '+jobId+', going back to job list';
            global.showMessage(msg, 'info');
            clearTimeout(refreshPhaseTimeout[jobId]);
            logger('INFO', 'Job deleted '+jobId);
            $('#'+jobId).remove();
        } catch (e) {
            logger('ERROR', 'destroyJobSuccess failed '+jobId, e);
        }
    };
    var destroyJobError = function(jobId, xhr, status, exception){
        $('#loading').hide();
        logger('ERROR', 'destroyJob '+jobId, exception);
        var msg = xhr.responseText.match(/<pre>[\s\S]*<\/pre>/g)
        if (msg && msg.length != 0) {
            msg = msg[0].replace(/<\/?pre>/g,'');
        }
        var msg = 'Cannot delete job ' + jobId + ': ' + msg;
        global.showMessage(msg, 'danger');
    };

    //----------

    return {
        initClient: initClient,
        prepareTable: prepareTable,
        getJobList: getJobList,
        getJobListDetails: getJobListDetails,
        setShowArchived: setShowArchived,
        isReadOnly: isReadOnly,
        isExternal: isExternal,
        selectJob: selectJob,
        createJob: createJob,
        createTestJob: createTestJob,
        displaySingleJob: displaySingleJob,
        displayParamForm: displayParamForm,
        displayParamFormInput: displayParamFormInput,
        get client_endpoint() { return client_endpoint; },
        client_endpoint_jdl: client_endpoint_jdl,
        client_endpoint_jobs: client_endpoint_jobs,
        client_endpoint_job_edit: client_endpoint_job_edit,
        client_endpoint_job_form: client_endpoint_job_form,
        client_endpoint_job_definition: client_endpoint_job_definition,
        client_endpoint_proxy: client_endpoint_proxy,
    }

})(jQuery);
